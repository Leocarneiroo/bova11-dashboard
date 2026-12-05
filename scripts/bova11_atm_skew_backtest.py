#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Backtest do skew ATM (strike mais próximo do spot) contra o movimento do
BOVA11 no pregão seguinte.

Diferença em relação a scripts/bova11_skew_backtest.py: lá o skew do dia é a
média das IVs de TODOS os strikes dentro do range (148–188). Aqui só entra o
ATM: para cada vencimento, interpola-se call IV e put IV no strike do spot e
usa-se skew = put_iv(ATM) − call_iv(ATM). O skew do dia é a média entre os
vencimentos, igual à convenção do dashboard.

Regra:
  skew ATM > 0 -> prevê QUEDA no pregão seguinte
  skew ATM < 0 -> prevê ALTA  no pregão seguinte

Uso:
  python3 scripts/bova11_atm_skew_backtest.py
  python3 scripts/bova11_atm_skew_backtest.py --prices /tmp/bova11_daily.csv
"""

import argparse
import datetime as dt
import json
import os
import sys
from collections import OrderedDict
from math import comb

_BASEDIR = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.join(_BASEDIR, '..')
sys.path.insert(0, _BASEDIR)

from bova11_skew_history import (  # noqa: E402
    read_fechamento_iv, is_primary_fechamento_file, extract_date_from_filename,
)

MESES = {'jan': 1, 'fev': 2, 'mar': 3, 'abr': 4, 'mai': 5, 'jun': 6,
         'jul': 7, 'ago': 8, 'set': 9, 'out': 10, 'nov': 11, 'dez': 12}
MESES_NOME = {1: 'jan', 2: 'fev', 3: 'mar', 4: 'abr', 5: 'mai', 6: 'jun',
              7: 'jul', 8: 'ago', 9: 'set', 10: 'out', 11: 'nov', 12: 'dez'}

DATA_DIR = os.path.join(_ROOT, 'data')
HISTORY = os.path.join(_ROOT, 'history', 'bova11_skew_history.json')
OUT_DEFAULT = os.path.join(_ROOT, 'docs', 'backtest_skew_atm_2026-12-05.md')


# ─────────────────────────────────────────────────────────────────────────────
# PREÇO E CALENDÁRIO
# ─────────────────────────────────────────────────────────────────────────────

def load_prices(csv_path):
    """Fechamentos do yfinance (CSV multi-header) -> OrderedDict {date: close}."""
    import pandas as pd

    df = pd.read_csv(csv_path, header=[0, 1], index_col=0, parse_dates=True)
    df.columns = [c[0] for c in df.columns]
    close = df['Close'].dropna()
    return OrderedDict((k.date(), float(v)) for k, v in close.items())


def expiry_date(label, session):
    """'11 dez W2' + 04/dez/2026 -> date(2026, 12, 11); rola o ano quando precisa."""
    import re

    m = re.match(r'(\d{1,2})\s+([a-z]{3})', label.strip().lower())
    if not m or m.group(2) not in MESES:
        return None
    d = dt.date(session.year, MESES[m.group(2)], int(m.group(1)))
    if d < session:
        d = dt.date(session.year + 1, d.month, d.day)
    return d


# ─────────────────────────────────────────────────────────────────────────────
# ATM
# ─────────────────────────────────────────────────────────────────────────────

def _interp_at(pts, spot, max_gap=0.06):
    """IV no spot por interpolação linear entre os strikes vizinhos.

    pts: lista ordenada [(strike, iv)]. Sem par em torno do spot, aceita o
    strike mais próximo desde que esteja a menos de max_gap do spot.
    """
    if not pts:
        return None
    for k, v in pts:
        if abs(k - spot) < 1e-9:
            return v
    lo = [p for p in pts if p[0] < spot]
    hi = [p for p in pts if p[0] > spot]
    if lo and hi:
        k0, v0 = lo[-1]
        k1, v1 = hi[0]
        if k1 > k0:
            return v0 + (v1 - v0) * (spot - k0) / (k1 - k0)
    k, v = min(pts, key=lambda p: abs(p[0] - spot))
    return v if abs(k - spot) / spot <= max_gap else None


def atm_skew(records, spot, mode='interp'):
    """skew ATM de um vencimento: put_iv − call_iv no strike do spot."""
    if mode == 'nearest':
        calls = [(r['strike'], r['call_iv']) for r in records if r['call_iv'] is not None]
        puts = [(r['strike'], r['put_iv']) for r in records if r['put_iv'] is not None]
        if not calls or not puts:
            return None
        kc, cv = min(calls, key=lambda p: abs(p[0] - spot))
        kp, pv = min(puts, key=lambda p: abs(p[0] - spot))
        if abs(kc - spot) / spot > 0.06 or abs(kp - spot) / spot > 0.06:
            return None
        return pv - cv

    calls = sorted((r['strike'], r['call_iv']) for r in records if r['call_iv'] is not None)
    puts = sorted((r['strike'], r['put_iv']) for r in records if r['put_iv'] is not None)
    c = _interp_at(calls, spot)
    p = _interp_at(puts, spot)
    if c is None or p is None:
        return None
    return p - c


def collect_per_expiry(prices):
    """Lê cada CSV de fechamento uma única vez e guarda o skew ATM por vencimento.

    Retorna {date: {label: {'interp': x, 'nearest': y}}}.
    """
    files_by_date = {}
    for fname in os.listdir(DATA_DIR):
        if not is_primary_fechamento_file(fname):
            continue
        dia, mes, _ = extract_date_from_filename(fname)
        if not dia or mes not in MESES:
            continue
        d = dt.date(2026, MESES[mes], int(dia))
        files_by_date.setdefault(d, []).append(fname)

    cache = {}
    for d, fnames in sorted(files_by_date.items()):
        spot = prices.get(d)
        if not spot:
            continue
        per_expiry = {}
        for fname in sorted(fnames):
            label = fname.split('venc ', 1)[-1].split(' fechamento', 1)[0].strip()
            records = read_fechamento_iv(os.path.join(DATA_DIR, fname))
            if len(records) < 2 or label in per_expiry:
                continue
            s_interp = atm_skew(records, spot, mode='interp')
            s_near = atm_skew(records, spot, mode='nearest')
            if s_interp is None and s_near is None:
                continue
            per_expiry[label] = {'interp': s_interp, 'nearest': s_near}
        if per_expiry:
            cache[d] = per_expiry
    return cache


def aggregate(cache, field='interp', choice='mean'):
    """Agrega os vencimentos em um skew por dia.

    choice: 'mean' (média), 'median' (mediana) ou 'front' (vencimento mais próximo).
    Retorna (dict {date: (skew, n_venc)}, lista de todos os skews por vencimento).
    """
    import statistics

    out = {}
    all_values = []
    for d, per in sorted(cache.items()):
        vals = {k: v[field] for k, v in per.items() if v[field] is not None}
        if not vals:
            out[d] = (None, 0)
            continue
        all_values.extend(vals.values())

        if choice == 'front':
            dated = []
            for label, s in vals.items():
                e = expiry_date(label, d)
                if e and e > d:
                    dated.append((e, s))
            out[d] = (min(dated, key=lambda x: x[0])[1] if dated else None, len(vals))
        elif choice == 'median':
            out[d] = (statistics.median(vals.values()), len(vals))
        else:
            out[d] = (sum(vals.values()) / len(vals), len(vals))
    return out, all_values


# ─────────────────────────────────────────────────────────────────────────────
# BACKTEST
# ─────────────────────────────────────────────────────────────────────────────

def backtest(series, prices):
    """Cruza o skew de cada dia com a variação até o pregão seguinte."""
    sessions = sorted(prices)
    pos = {d: i for i, d in enumerate(sessions)}
    rows = []

    for d in sorted(series):
        skew, n_exp = series[d]
        row = {'date': d, 'skew': None if skew is None else round(skew, 2),
               'n_exp': n_exp, 'close': prices.get(d), 'next_date': None,
               'next_close': None, 'move': None, 'signal': None,
               'hit': None, 'reason': None}

        if skew is None:
            row['reason'] = 'sem ATM'
            rows.append(row)
            continue
        if d not in pos:
            row['reason'] = 'sem fechamento'
            rows.append(row)
            continue
        i = pos[d]
        if i + 1 >= len(sessions):
            row['reason'] = 'aguardando pregão seguinte'
            rows.append(row)
            continue

        nxt = sessions[i + 1]
        p0, p1 = prices[d], prices[nxt]
        move = (p1 / p0 - 1.0) * 100.0
        row.update({'next_date': nxt, 'next_close': p1, 'move': move})

        if row['skew'] > 0:
            row['signal'] = 'baixa'
            row['hit'] = move < 0
        elif row['skew'] < 0:
            row['signal'] = 'alta'
            row['hit'] = move > 0
        else:
            row['signal'] = 'neutro'
            row['reason'] = 'skew 0'

        if abs(move) < 1e-9:
            row['hit'] = None
            row['reason'] = 'fechamento igual'
        rows.append(row)
    return rows


def summarize(rows):
    tested = [r for r in rows if r['hit'] is not None]
    down = [r for r in tested if r['signal'] == 'baixa']
    up = [r for r in tested if r['signal'] == 'alta']

    def pct(a, b):
        return 100.0 * a / b if b else float('nan')

    return {
        'n': len(tested), 'hits': sum(1 for r in tested if r['hit']),
        'down_n': len(down), 'down_hits': sum(1 for r in down if r['hit']),
        'up_n': len(up), 'up_hits': sum(1 for r in up if r['hit']),
        'down_rate': pct(sum(1 for r in down if r['hit']), len(down)),
        'up_rate': pct(sum(1 for r in up if r['hit']), len(up)),
        'base_fall': pct(sum(1 for r in tested if r['move'] < 0), len(tested)),
        'base_rise': pct(sum(1 for r in tested if r['move'] > 0), len(tested)),
        'tested': tested, 'rows': rows,
    }


def binom_p_two_sided(k, n):
    if n == 0:
        return 1.0
    dist = [comb(n, i) / 2 ** n for i in range(n + 1)]
    obs = dist[k]
    return min(1.0, sum(p for p in dist if p <= obs + 1e-12))


def bucket(skew):
    a = abs(skew)
    return '0–2' if a < 2 else ('2–5' if a < 5 else ('5–10' if a < 10 else '≥10'))


def by(rows, keyfn):
    g = OrderedDict()
    for r in rows:
        k = keyfn(r)
        if k is None:
            continue
        g.setdefault(k, [0, 0])
        g[k][0] += 1
        g[k][1] += 1 if r['hit'] else 0
    return [(k, v[1], v[0], 100.0 * v[1] / v[0]) for k, v in g.items()]


# ─────────────────────────────────────────────────────────────────────────────
# RELATÓRIO
# ─────────────────────────────────────────────────────────────────────────────

def row_md(r):
    if r['move'] is None:
        return '| %s | %s | — | — | — | %s |' % (
            r['date'].strftime('%d/%m'),
            ('%+.2f' % r['skew']) if r['skew'] is not None else '—',
            r['reason'] or '—')
    res = 'ACERTO' if r['hit'] else ('ERRO' if r['hit'] is False else '—')
    return '| %s | %+.2f | %s | %.2f → %.2f | %+.2f%% | %s |' % (
        r['date'].strftime('%d/%m'), r['skew'], r['signal'].upper(),
        r['close'], r['next_close'], r['move'], res)


def build_report(s, ref, alt_nearest, alt_front, alt_median, agree, dist, generated_at):
    w = []
    p = w.append

    p('# Backtest — Skew ATM × movimento do BOVA11 no pregão seguinte')
    p('')
    p('Gerado em %s · skew de `history/bova11_skew_history.json` (apenas as datas) · '
      'preço de fechamento `BOVA11.SA` (yfinance).' % generated_at)
    p('')
    p('Reproduzir: `.venv/bin/python scripts/bova11_atm_skew_backtest.py`')
    p('')
    p('## Metodologia')
    p('')
    p('Para cada sessão e cada vencimento:')
    p('')
    p('1. lê as IVs por strike do CSV de fechamento (mesmo parser do dashboard);')
    p('2. interpola linearmente **call IV** e **put IV** no strike do fechamento do dia (ATM);')
    p('3. `skew do vencimento = put_iv(ATM) − call_iv(ATM)`;')
    p('4. `skew do dia = média simples entre os vencimentos` (convenção do dashboard).')
    p('')
    p('Regra: **skew ATM > 0** prevê queda · **skew ATM < 0** prevê alta.')
    p('')
    p('## Resumo')
    p('')
    p('| Recorte | Dias | Acertos | Erros | Acurácia |')
    p('|---|---:|---:|---:|---:|')
    p('| Skew ATM positivo → previu **queda** | %d | %d | %d | **%.1f%%** |' % (
        s['down_n'], s['down_hits'], s['down_n'] - s['down_hits'], s['down_rate']))
    p('| Skew ATM negativo → previu **alta** | %d | %d | %d | **%.1f%%** |' % (
        s['up_n'], s['up_hits'], s['up_n'] - s['up_hits'], s['up_rate']))
    p('| **Geral** | %d | %d | %d | **%.1f%%** |' % (
        s['n'], s['hits'], s['n'] - s['hits'], 100.0 * s['hits'] / s['n']))
    p('')
    p('Taxa-base: **%.1f%%** dos pregões caíram, **%.1f%%** subiram.' % (
        s['base_fall'], s['base_rise']))
    p('')
    p('| Comparação | Acurácia | Taxa-base | Ganho |')
    p('|---|---:|---:|---:|')
    p('| Previu queda | %.1f%% | %.1f%% | %+.1f pp |' % (
        s['down_rate'], s['base_fall'], s['down_rate'] - s['base_fall']))
    p('| Previu alta | %.1f%% | %.1f%% | %+.1f pp |' % (
        s['up_rate'], s['base_rise'], s['up_rate'] - s['base_rise']))
    p('')
    p('Significância (binomial bilateral, H0 = 50%%): geral p=%.2f · queda p=%.2f · alta p=%.2f.' % (
        binom_p_two_sided(s['hits'], s['n']),
        binom_p_two_sided(s['down_hits'], s['down_n']),
        binom_p_two_sided(s['up_hits'], s['up_n'])))
    p('')
    p('## ATM vs. faixa 148–188')
    p('')
    p('| Sinal | Faixa (todos os strikes) | ATM | Diferença |')
    p('|---|---:|---:|---:|')
    p('| Previu queda | %.1f%% | %.1f%% | %+.1f pp |' % (
        ref['down_rate'], s['down_rate'], s['down_rate'] - ref['down_rate']))
    p('| Previu alta | %.1f%% | %.1f%% | %+.1f pp |' % (
        ref['up_rate'], s['up_rate'], s['up_rate'] - ref['up_rate']))
    p('| Geral | %.1f%% | %.1f%% | %+.1f pp |' % (
        100.0 * ref['hits'] / ref['n'], 100.0 * s['hits'] / s['n'],
        100.0 * s['hits'] / s['n'] - 100.0 * ref['hits'] / ref['n']))
    p('')
    p('Concordância de sinal entre ATM e faixa: **%d de %d dias (%.1f%%)**.' % (
        agree[0], agree[1], 100.0 * agree[0] / agree[1] if agree[1] else 0))
    p('')
    p('## Robustez')
    p('')
    p('| Variante | Previu queda | Previu alta | Geral |')
    p('|---|---:|---:|---:|')
    p('| ATM interpolado (principal) | %.1f%% (%d/%d) | %.1f%% (%d/%d) | %.1f%% |' % (
        s['down_rate'], s['down_hits'], s['down_n'],
        s['up_rate'], s['up_hits'], s['up_n'], 100.0 * s['hits'] / s['n']))
    p('| ATM no strike mais próximo (sem interpolar) | %.1f%% (%d/%d) | %.1f%% (%d/%d) | %.1f%% |' % (
        alt_nearest['down_rate'], alt_nearest['down_hits'], alt_nearest['down_n'],
        alt_nearest['up_rate'], alt_nearest['up_hits'], alt_nearest['up_n'],
        100.0 * alt_nearest['hits'] / alt_nearest['n']))
    p('| ATM só do vencimento mais próximo | %.1f%% (%d/%d) | %.1f%% (%d/%d) | %.1f%% |' % (
        alt_front['down_rate'], alt_front['down_hits'], alt_front['down_n'],
        alt_front['up_rate'], alt_front['up_hits'], alt_front['up_n'],
        100.0 * alt_front['hits'] / alt_front['n']))
    p('| ATM mediana entre vencimentos | %.1f%% (%d/%d) | %.1f%% (%d/%d) | %.1f%% |' % (
        alt_median['down_rate'], alt_median['down_hits'], alt_median['down_n'],
        alt_median['up_rate'], alt_median['up_hits'], alt_median['up_n'],
        100.0 * alt_median['hits'] / alt_median['n']))
    p('')
    p('Dispersão dos %d skews ATM por vencimento: mediana %+.2f pp · p10 %+.2f · p90 %+.2f · '
      '%d casos com \\|skew\\| > 15 pp.' % (
          dist['n'], dist['median'], dist['p10'], dist['p90'], dist['extremos']))
    p('')
    p('## Acurácia por mês (ATM)')
    p('')
    p('| Mês | Dias | Acertos | Acurácia |')
    p('|---|---:|---:|---:|')
    for nome, hit, n, rate in by(s['tested'], lambda r: MESES_NOME[r['date'].month]):
        p('| %s | %d | %d | %.1f%% |' % (nome, n, hit, rate))
    p('')
    p('## Acurácia por magnitude do skew ATM')
    p('')
    p('| \\|skew\\| (pp) | Dias | Acertos | Acurácia |')
    p('|---|---:|---:|---:|')
    ordem = {'0–2': 0, '2–5': 1, '5–10': 2, '≥10': 3}
    for nome, hit, n, rate in sorted(by(s['tested'], lambda r: bucket(r['skew'])),
                                     key=lambda x: ordem.get(x[0], 9)):
        p('| %s | %d | %d | %.1f%% |' % (nome, n, hit, rate))
    p('')
    p('## Tabela completa (%d de %d sessões com ATM)' % (s['n'], len(s['rows'])))
    p('')
    p('| Dia | Skew ATM (pp) | Sinal | Fechamento | Variação seguinte | Resultado |')
    p('|---|---:|---|---|---:|---|')
    for r in s['rows']:
        p(row_md(r))
    p('')
    p('## Só os erros (%d)' % (s['n'] - s['hits']))
    p('')
    p('| Dia | Skew ATM (pp) | Sinal | Fechamento | Variação seguinte | Resultado |')
    p('|---|---:|---|---|---:|---|')
    for r in s['tested']:
        if not r['hit']:
            p(row_md(r))
    p('')
    p('## Ressalvas')
    p('')
    p('- Interpolação linear entre os dois strikes vizinhos do spot; quando não há par '
      'em torno do spot, aceita o strike mais próximo a até 6% de distância (senão o dia fica sem ATM).')
    p('- Skew ATM é a diferença de IV entre put e call **no mesmo strike**; em opções '
      'americanas da B3 isso carrega prêmio de exercício antecipado, diferente do skew de smile puro.')
    p('- Vencimentos no dia do vencimento (T=0) entram na média, mas têm IV instável.')
    p('- IVs ilíquidas distorcem o ATM: em 04/dez o vencimento `30 dez W5` tem call IV de '
      '37,55% no strike 167 contra 21–26% nos strikes vizinhos, o que empurra o skew daquele '
      'vencimento para −15,4 pp.')
    p('- As faixas de magnitude têm amostras pequenas (5–10 pp: 12 dias; ≥10 pp: 8 dias), '
      'então a curva por magnitude não é monotônica nem confiável.')
    p('')

    return '\n'.join(w)


def main():
    ap = argparse.ArgumentParser(description='Backtest do skew ATM vs. movimento seguinte do BOVA11')
    ap.add_argument('--prices', default='/tmp/bova11_daily.csv')
    ap.add_argument('--history', default=HISTORY)
    ap.add_argument('--out', default=OUT_DEFAULT)
    args = ap.parse_args()

    prices = load_prices(args.prices)

    cache = collect_per_expiry(prices)
    series_mean, per_exp_vals = aggregate(cache, 'interp', 'mean')
    rows = backtest(series_mean, prices)
    s = summarize(rows)

    alt_nearest = summarize(backtest(aggregate(cache, 'nearest', 'mean')[0], prices))
    alt_front = summarize(backtest(aggregate(cache, 'interp', 'front')[0], prices))
    alt_median = summarize(backtest(aggregate(cache, 'interp', 'median')[0], prices))

    import numpy as np
    import statistics as st
    dist = {
        'n': len(per_exp_vals),
        'median': st.median(per_exp_vals) if per_exp_vals else 0,
        'p10': float(np.percentile(per_exp_vals, 10)) if per_exp_vals else 0,
        'p90': float(np.percentile(per_exp_vals, 90)) if per_exp_vals else 0,
        'extremos': sum(1 for v in per_exp_vals if abs(v) > 15),
    }

    # referência: skew da faixa 148–188 (mesma base já publicada)
    from bova11_skew_backtest import load_skew, evaluate, summarize as ref_sum
    ref = ref_sum(evaluate(load_skew(args.history), prices))

    # concordância de sinal
    ref_rows = {r['date']: r for r in evaluate(load_skew(args.history), prices)}
    agree = [0, 0]
    for r in rows:
        rr = ref_rows.get(r['date'])
        if r['skew'] is None or not rr or rr['skew'] is None or r['skew'] == 0 or rr['skew'] == 0:
            continue
        agree[1] += 1
        agree[0] += 1 if (r['skew'] > 0) == (rr['skew'] > 0) else 0

    report = build_report(s, ref, alt_nearest, alt_front, alt_median, tuple(agree),
                          dist, dt.datetime.now().strftime('%d/%m/%Y %H:%M'))
    with open(args.out, 'w', encoding='utf-8') as f:
        f.write(report)

    print('ATM — pregões avaliados: %d' % s['n'])
    print('  previu queda : %d/%d = %.1f%%' % (s['down_hits'], s['down_n'], s['down_rate']))
    print('  previu alta  : %d/%d = %.1f%%' % (s['up_hits'], s['up_n'], s['up_rate']))
    print('  geral        : %d/%d = %.1f%%' % (s['hits'], s['n'], 100.0 * s['hits'] / s['n']))
    print('  taxa-base    : quedas %.1f%% / altas %.1f%%' % (s['base_fall'], s['base_rise']))
    print('  concordância com faixa: %d/%d' % tuple(agree))
    print('Relatório: %s' % args.out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
