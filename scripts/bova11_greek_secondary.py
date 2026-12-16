#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Relatório de gregas secundárias (charm, vanna, vomma, color, speed).

Lê as cadeias de opções de data/ para as duas sessões mais recentes com CSV,
calcula as gregas que não vêm prontas da B3 via Black-Scholes (r = q = 0) e
grava docs/relatorio_grex_secundarias_<sessão>.md.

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

from bova11_shared import parse_b3_close_csv  # noqa: E402
from bova11_skew_history import is_primary_fechamento_file, extract_date_from_filename  # noqa: E402
from bova11_expiry_family import matches_expiry_label  # noqa: E402

DATA = os.path.join(_ROOT, 'data')
DOCS = os.path.join(_ROOT, 'docs')
MESES = {'jan': 1, 'fev': 2, 'mar': 3, 'abr': 4, 'mai': 5, 'jun': 6,
         'jul': 7, 'ago': 8, 'set': 9, 'out': 10, 'nov': 11, 'dez': 12}
def _session_files(session):
    for f in os.listdir(DATA):
        if not is_primary_fechamento_file(f):
            continue
        d, m, _ = extract_date_from_filename(f)
        if not d or not m or dt.date(2026, MESES[m], int(d)) != session:
            continue
        yield os.path.join(DATA, f)


def _session_has_greeks(session):
    """Só serve sessão cujo fechamento traz delta/gamma/IV (não a tabela de volume)."""
    return any(parse_b3_close_csv(path, ref_date=session.isoformat())
               for path in _session_files(session))


def discover_sessions():
    """As duas sessões mais recentes com fechamento completo (com gregas) e seus spots."""
    import json

    found = set()
    for f in os.listdir(DATA):
        if not is_primary_fechamento_file(f):
            continue
        d, m, _ = extract_date_from_filename(f)
        if d and m in MESES:
            found.add(dt.date(2026, MESES[m], int(d)))
    found = sorted(found)
    if len(found) < 2:
        raise SystemExit('preciso de pelo menos duas sessões com CSV em data/')
    complete = [d for d in reversed(found) if _session_has_greeks(d)][:2]
    if len(complete) < 2:
        raise SystemExit('preciso de pelo menos duas sessões com gregas em data/')
    d1, d2 = complete[1], complete[0]
    with open(os.path.join(_ROOT, 'history', 'bova11_spot_history.json'), encoding='utf-8') as f:
        hist = json.load(f)
    spots = {d: hist.get(d.isoformat(), {}).get('spot') for d in (d1, d2)}
    return d1, d2, spots


D1, D2, SPOTS = discover_sessions()


def expiry_date(label, session):
    m = re.match(r'(\d{1,2})\s+([a-z]{3})', label.lower())
    if not m:
        return None
    month, day = MESES[m.group(2)], int(m.group(1))
    year = session.year + (1 if (month, day) < (session.month, session.day) else 0)
    return dt.date(year, month, day)


def bs_secondary(S, K, sigma, t):
    """Gregas secundárias por contrato (BS europeu, r = q = 0)."""
    if sigma <= 0 or t <= 0 or S <= 0 or K <= 0:
        return None
    st = sigma * math.sqrt(t)
    d1 = (math.log(S / K) + 0.5 * sigma * sigma * t) / st
    d2 = d1 - st
    pdf = math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi)
    gamma = pdf / (S * st)
    vega = S * pdf * math.sqrt(t)

    # color = dGamma/dT, aproximado por 1 dia
    h = 1 / 365.0
    t2 = t + h
    st2 = sigma * math.sqrt(t2)
    d12 = (math.log(S / K) + 0.5 * sigma * sigma * t2) / st2
    pdf2 = math.exp(-0.5 * d12 * d12) / math.sqrt(2 * math.pi)
    color_per_day = pdf2 / (S * st2) - gamma

    return {
        # charm na convenção do projeto (bova11_shared.bs_charm_delta): delta
        # decaindo com o passar do tempo, r = q = 0
        'charm': pdf * d2 / (2.0 * t),
        'vanna': -pdf * d2 / sigma,
        'vomma': vega * d1 * d2 / sigma,
        'speed': -gamma / S * (d1 / st + 1),
        'color': color_per_day,
    }


def load(session):
    rows = []
    for f in os.listdir(DATA):
        if not is_primary_fechamento_file(f):
            continue
        d, m, _ = extract_date_from_filename(f)
        if not d or not m or dt.date(2026, MESES[m], int(d)) != session:
            continue
        label = f.split('venc ', 1)[-1].split(' fechamento', 1)[0].strip()
        for r in parse_b3_close_csv(os.path.join(DATA, f), ref_date=session.isoformat()):
            if not matches_expiry_label(r['call_ticker'], r['put_ticker'], label):
                continue
            T = (expiry_date(label, session) - session).days
            if T > 0:
                rows.append({'label': label, 'T': T, **r})
    return rows


def analyse(rows, spot):
    """Agrega as gregas por vencimento e por strike, ponderando por OI."""
    oi_all = oi_iv = 0.0
    by_exp = defaultdict(lambda: defaultdict(float))
    by_strike = defaultdict(lambda: defaultdict(float))
    total = defaultdict(float)
    n_legs = n_noiv = n_noiv_all = 0

    for r in rows:
        for side in ('call', 'put'):
            n_legs += 1
            oi = r.get(side + '_oi') or 0.0
            iv = r.get(side + '_iv')
            oi_all += oi
            if iv is None:
                n_noiv_all += 1
            if oi == 0:
                continue
            if iv is None:
                n_noiv += 1
                continue
            oi_iv += oi
            g = bs_secondary(spot, r['strike'], iv / 100.0, r['T'] / 365.0)
            if not g:
                continue
            for k, v in g.items():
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
            'n_noiv_all': n_noiv_all,
            'T': {r['label']: r['T'] for r in rows}}


def sci(v):
    if v == 0:
        return '0'
    return '%+.2e' % v


def mil(v):
    return '%+.3fM' % (v / 1e6)


def build_report(a1, a2, path):
    lines = []
    w = lines.append

    w('# Relatório de gregas secundárias')
    w('')
    w('Sessões: **%s** (spot %.2f) e **%s** (spot %.2f). Gerado em %s.' % (
        D1.strftime('%d/%m/%Y'), SPOTS[D1], D2.strftime('%d/%m/%Y'), SPOTS[D2],
        dt.datetime.now().strftime('%d/%m/%Y %H:%M')))
    w('')
    w('Reproduzir: `.venv/bin/python scripts/bova11_greek_secondary.py`')
    w('')
    w('## 1. O que existe nos dados')
    w('')
    w('| Grega | Origem | Precisa de |')
    w('|---|---|---|')
    w('| Delta, gamma, theta, vega, rho | direto do CSV da B3 | — |')
    w('| Open interest, volume | arquivo ` Volume).csv` | — |')
    w('| Volatilidade implícita | CSV de fechamento | — |')
    w('| **Charm** (dΔ/dT) | derivada | IV, T, spot |')
    w('| **Vanna** (d²V/dSdσ) | derivada | IV, T, spot |')
    w('| **Vomma** (d²V/dσ²) | derivada | IV, T, spot |')
    w('| **Color** (dΓ/dT) | derivada por diferença finita de 1 dia | IV, T, spot |')
    w('| **Speed** (d³V/dS³) | derivada | IV, T, spot |')
    w('')
    w('Fórmulas em Black-Scholes europeu com `r = q = 0` (a mesma convenção do módulo CEX do dashboard).')
    w('')
    w('## 2. Cobertura')
    w('')
    w('| Sessão | Pernas | Sem IV (com OI) | OI com IV |')
    w('|---|---:|---:|---:|')
    for d, a in ((D1, a1), (D2, a2)):
        w('| %s | %d | %.0f%% | %.0f%% (%.0fM de %.0fM) |' % (
            d.strftime('%d/%m'), a['n_legs'], 100 * a['n_noiv'] / a['n_legs'],
            100 * a['oi_iv'] / a['oi_all'] if a['oi_all'] else 0,
            a['oi_iv'] / 1e6, a['oi_all'] / 1e6))
    w('')
    w('As gregas secundárias só existem para contratos com IV. As pernas sem IV (com ou sem OI) '
      'são %.0f%% em %s e %.0f%% em %s; a cobertura de OI da tabela mostra o peso que isso tem '
      'no agregado.' % (
          100 * a1['n_noiv_all'] / a1['n_legs'], D1.strftime('%d/%m'),
          100 * a2['n_noiv_all'] / a2['n_legs'], D2.strftime('%d/%m')))
    w('')
    w('## 3. Resumo por sessão (agregado ponderado por OI)')
    w('')
    w('| Grega | %s | %s | Variação |' % (D1.strftime('%d/%m'), D2.strftime('%d/%m')))
    w('|---|---:|---:|---:|')
    labels = [('cex', 'CEX (charm/dia × OI)'), ('vanna', 'Vanna (× OI)'),
              ('vomma', 'Vomma (× OI)'), ('color', 'Color (ΔΓ/dia × OI)'),
              ('speed', 'Speed (dΓ/dS × OI)')]
    for key, name in labels:
        v1, v2 = a1['total'].get(key, 0.0), a2['total'].get(key, 0.0)
        if key == 'cex':
            fmt = mil
        elif key == 'vanna':
            fmt = lambda v: '%.2fB' % (v / 1e9)
        else:
            fmt = sci
        var = ('%+.0f%%' % (100 * (v2 / v1 - 1))) if v1 else '—'
        w('| %s | %s | %s | %s |' % (name, fmt(v1), fmt(v2), var))
    w('')
    w('Como ler o sinal: vanna positiva = a exposição a vol cresce quando o spot sobe; '
      'vomma positivo = choque de vol aumenta o vega; color é dΓ/dT por dia (negativo = o gamma '
      'cresce conforme o vencimento se aproxima, positivo = diminui); speed é dΓ/dS.')
    w('')
    w('## 4. Charm por vencimento (CEX, %s)' % D2.strftime('%d/%m'))
    w('')
    w('| Vencimento | T (dias) | CEX |')
    w('|---|---:|---:|')
    for lab in sorted(a2['by_exp'], key=lambda x: a2['T'][x]):
        w('| %s | %d | %s |' % (lab, a2['T'][lab], mil(a2['by_exp'][lab]['cex'])))
    w('')
    front_exp = max(a2['by_exp'], key=lambda lab: abs(a2['by_exp'][lab].get('cex', 0.0)))
    front_share_exp = 0.0
    cex_gross = sum(abs(a2['by_exp'][lab].get('cex', 0.0)) for lab in a2['by_exp'])
    if cex_gross:
        front_share_exp = 100 * abs(a2['by_exp'][front_exp].get('cex', 0.0)) / cex_gross
    w('O maior |CEX| está em **%s** (T = %d dias), com %.0f%% da soma dos módulos por '
      'vencimento. A magnitude depende do OI com IV de cada série — não só de T — e no '
      'próprio dia do vencimento (T = 0) o charm diverge e deixa de ser confiável.' % (
          front_exp, a2['T'][front_exp], front_share_exp))
    w('')
    w('## 5. Top strikes por grega (%s)' % D2.strftime('%d/%m'))
    w('')
    w('| Grega | Strikes dominantes |')
    w('|---|---|')
    for key, name in (('cex', 'Charm (CEX)'), ('vomma', 'Vomma'), ('color', 'Color'), ('speed', 'Speed')):
        top = sorted(((k, v[key]) for k, v in a2['by_strike'].items() if v.get(key)),
                     key=lambda x: -abs(x[1]))[:6]
        if key == 'cex':
            cell = ', '.join('K%g %s' % (k, mil(v)) for k, v in top)
        else:
            cell = ', '.join('K%g %s' % (k, sci(v)) for k, v in top)
        w('| %s | %s |' % (name, cell))
    w('')
    spot_ref = int(round(SPOTS[D2]))
    w('## 6. Região em torno do spot (%d–%d, %s)' % (
        spot_ref - 8, spot_ref + 8, D2.strftime('%d/%m')))
    w('')
    w('| Strike | CEX | Vomma | Color | Speed |')
    w('|---:|---:|---:|---:|---:|')
    for k in range(spot_ref - 8, spot_ref + 9):
        v = a2['by_strike'].get(float(k))
        if not v:
            continue
        w('| %d | %s | %s | %s | %s |' % (
            k, mil(v['cex']), sci(v['vomma']), sci(v['color']), sci(v['speed'])))
    w('')
    w('## 7. Leitura')
    w('')
    cex1, cex2 = a1['total'].get('cex', 0.0), a2['total'].get('cex', 0.0)
    if cex1 and cex2 and cex1 * cex2 > 0:
        if abs(cex2) > abs(cex1):
            cex_change = 'ficou %.1f× mais intenso' % (abs(cex2 / cex1))
        else:
            cex_change = 'recuou para %.0f%% do valor anterior' % (100 * abs(cex2 / cex1))
    else:
        cex_change = 'passou de %s para %s' % (mil(cex1), mil(cex2))
    front = max(a2['by_exp'], key=lambda lab: abs(a2['by_exp'][lab].get('cex', 0.0)))
    front_share = 0.0
    cex_gross2 = sum(abs(a2['by_exp'][lab].get('cex', 0.0)) for lab in a2['by_exp'])
    if cex_gross2:
        front_share = 100 * abs(a2['by_exp'][front].get('cex', 0.0)) / cex_gross2

    top_color = sorted(((k, v.get('color', 0.0)) for k, v in a2['by_strike'].items()),
                       key=lambda x: -abs(x[1]))[:3]
    top_charm = sorted(((k, v.get('cex', 0.0)) for k, v in a2['by_strike'].items()),
                       key=lambda x: -abs(x[1]))[:3]
    w('- Color (dΓ/dT) se concentra em %s; charm (CEX) em %s — o miolo em volta do spot %.2f.' % (
        ', '.join('K%g (%s)' % (k, sci(v)) for k, v in top_color),
        ', '.join('K%g (%s)' % (k, mil(v)) for k, v in top_charm),
        SPOTS[D2]))
    w('- O CEX %s entre as sessões (de %s para %s); o maior módulo por vencimento é **%s** '
      '(%.0f%% da soma dos módulos). Charm é o decaimento de delta do livro por dia e é '
      'amplificado pelo OI com IV, não apenas pelo prazo.' % (
          cex_change, mil(cex1), mil(cex2), front, front_share))
    color2 = a2['total'].get('color', 0.0)
    if color2 < 0:
        w('- Color negativo: o gamma **cresce** conforme o vencimento se aproxima, amplificando '
          'movimentos até a data de exercício.')
    else:
        w('- Color positivo: o gamma **diminui** conforme o vencimento se aproxima — a '
          'amplificação está cedendo, não aumentando.')
    sp1, sp2 = a1['total'].get('speed', 0.0), a2['total'].get('speed', 0.0)
    if sp1:
        w('- Speed %s (de %s para %s): o perfil de gamma ao redor do spot está %s.' % (
            'mais que dobrou' if abs(sp2) > 2 * abs(sp1) else 'variou',
            sci(sp1), sci(sp2),
            'mais pontudo' if abs(sp2) > abs(sp1) else 'menos pontudo'))
    vom2 = a2['total'].get('vomma', 0.0)
    w('- Vomma %s no miolo: um choque de IV %s a exposição a vol onde está o OI grande.' % (
        'positivo' if vom2 > 0 else 'negativo',
        'aumenta' if vom2 > 0 else 'reduz'))
    w('')
    w('## 8. Limitações')
    w('')
    w('- Modelo **europeu**; opções da B3 são americanas e carregam prêmio de exercício antecipado.')
    w('- `r = q = 0`; juros e dividendos do período ignorados.')
    w('- Unidades de vomma/color/speed **não são R$**: servem para comparar concentração e sinal, '
      'não para somar com GEX/DEX.')
    w('- Color calculado por diferença finita de 1 dia, não por fórmula fechada.')
    w('- Charm e color divergem quando T → 0; não usar no próprio dia do vencimento.')
    w('- IV ausente em parte dos contratos (seção 2) e IV ruidosa em séries finas (ex.: 30 dez W5).')
    w('')

    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))


def main():
    a1 = analyse(load(D1), SPOTS[D1])
    a2 = analyse(load(D2), SPOTS[D2])
    path = os.path.join(DOCS, 'relatorio_grex_secundarias_%s.md' % D2.isoformat())
    build_report(a1, a2, path)
    print('CEX %s: %s -> %s' % ('charm/dia', mil(a1['total']['cex']), mil(a2['total']['cex'])))
    print('vomma: %s -> %s | color: %s -> %s | speed: %s -> %s' % (
        sci(a1['total']['vomma']), sci(a2['total']['vomma']),
        sci(a1['total']['color']), sci(a2['total']['color']),
        sci(a1['total']['speed']), sci(a2['total']['speed'])))
    print('Relatório: %s' % path)
    return 0


if __name__ == '__main__':
    sys.exit(main())
