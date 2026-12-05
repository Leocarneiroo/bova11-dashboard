#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Quebra o desempenho do modelo entre os dias em que ele prevê QUEDA e os dias
em que prevê ALTA, na mesma janela fora da amostra.

Compara três previsores:
  - LR   : regressão logística com as features do feature store (walk-forward)
  - SKEW : sinal do skew da faixa 148–188 (positivo = queda)
  - REGRA: short quando skew 140–180 no tercil alto OU VEX acima da mediana

Saída: docs/modelo_lados_2026-12-05.md

Uso:
  python3 scripts/bova11_model_sides.py
"""

import datetime as dt
import os
import sys

import numpy as np
import pandas as pd

_BASEDIR = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.join(_BASEDIR, '..')
sys.path.insert(0, _BASEDIR)

from bova11_signal_scan import walk_forward, MODEL_FEATS  # noqa: E402

FEATURES = os.path.join(_ROOT, 'history', 'bova11_features_2026.csv')
OUT = os.path.join(_ROOT, 'docs', 'modelo_lados_2026-12-05.md')
START = 60
DAYS_MONTH = 21.0


def pct(a, b):
    return 100.0 * a / b if b else float('nan')


def side_stats(g, side):
    """Acurácia e P&L tratando o lado previsto como operação."""
    if not len(g):
        return None
    long_side = side == 'alta'
    acc = pct((g.up == 1).sum() if long_side else (g.up == 0).sum(), len(g))
    pnl = 100.0 * float((g.ret if long_side else -g.ret).sum())
    return {'n': len(g), 'acc': acc, 'pnl': pnl, 'per': pnl / len(g),
            'ops_month': len(g) / len(g_full) * DAYS_MONTH if False else None}


def describe(g, side, total_days):
    if not len(g):
        return None
    long_side = side == 'alta'
    acc = pct((g.up == 1).sum() if long_side else (g.up == 0).sum(), len(g))
    pnl = 100.0 * float((g.ret if long_side else -g.ret).sum())
    return {'n': len(g), 'ops': len(g) / total_days * DAYS_MONTH,
            'acc': acc, 'pnl': pnl, 'per': pnl / len(g)}


def main():
    df = pd.read_csv(FEATURES).dropna(subset=['next_ret']).reset_index(drop=True)
    lr = walk_forward(df, MODEL_FEATS)
    lr['pred_up'] = lr.p > 0.5

    # janela comum: dias com skew 148-188 disponível
    skew_days = df.dropna(subset=['skew_148_188'])
    skew_oos = skew_days[skew_days.date.isin(lr.date)]
    lr_oos = lr[lr.date.isin(skew_oos.date)].copy()

    # previsores
    sk = skew_oos.copy()
    sk['up'] = sk.next_up
    sk['ret'] = sk.next_ret
    sk['pred_up'] = sk.skew_148_188 < 0

    # regra short-only (skew 140 tercil OU vex mediana), walk-forward
    reg_rows = []
    for i in range(START, len(df)):
        h_s = df.skew_140_180.iloc[:i].dropna()
        h_v = df.vex.iloc[:i].dropna()
        if len(h_s) < 40 or len(h_v) < 40:
            continue
        if pd.isna(df.skew_140_180.iloc[i]) or pd.isna(df.vex.iloc[i]):
            continue
        if df.skew_140_180.iloc[i] > h_s.quantile(0.67) or df.vex.iloc[i] > h_v.median():
            r = df.iloc[i]
            reg_rows.append({'date': r.date, 'ret': r.next_ret, 'up': r.next_up})
    reg = pd.DataFrame(reg_rows)

    w = []
    p = w.append
    p('# Queda vs alta: onde o modelo realmente acerta')
    p('')
    p('Gerado em %s · janela fora da amostra a partir da sessão %d (%.0f dias) · '
      'base `history/bova11_features_2026.csv`.' % (
          dt.datetime.now().strftime('%d/%m/%Y %H:%M'), START, len(lr_oos)))
    p('')
    p('Reproduzir: `.venv/bin/python scripts/bova11_model_sides.py`')
    p('')
    p('## Regra de leitura')
    p('')
    p('Cada previsão é uma operação: se o modelo diz **queda**, vende; se diz **alta**, compra. '
      'A acurácia é a fração de vezes que o lado previsto aconteceu; o P&L é o retorno somado '
      'das operações daquele lado, close a close, sem custos.')
    p('')
    p('## 1. Modelo combinado (LR) — separado por lado')
    p('')
    p('| Lado previsto | Ops | ops/mês | Acerto | P&L | P&L/op |')
    p('|---|---:|---:|---:|---:|---:|')
    for side, cond in (('queda', ~lr_oos.pred_up), ('alta', lr_oos.pred_up)):
        d = describe(lr_oos[cond], side, len(lr_oos))
        if d:
            p('| **%s** | %d | %.1f | %.1f%% | %+.1f%% | %+.2f%% |' % (
                side, d['n'], d['ops'], d['acc'], d['pnl'], d['per']))
    d = describe(lr_oos.assign(pred_up=False), 'queda', len(lr_oos))
    p('| *referência: sempre short* | %d | %.1f | %.1f%% | %+.1f%% | %+.2f%% |' % (
        d['n'], d['ops'], d['acc'], d['pnl'], d['per']))
    p('')
    p('O lado da **alta** é o problema: acerta menos que cara-ou-coroa e concentra o prejuízo. '
      'O lado da **queda** acerta mais, mas ainda perde para simplesmente vender todo dia.')
    p('')
    p('## 2. Faixas de probabilidade do LR')
    p('')
    p('| Probabilidade de alta | Lado | Ops | Acerto | P&L |')
    p('|---|---|---:|---:|---:|')
    bins = [(0.0, 0.35), (0.35, 0.45), (0.45, 0.5), (0.5, 0.55), (0.55, 0.65), (0.65, 1.01)]
    for lo, hi in bins:
        g = lr_oos[(lr_oos.p >= lo) & (lr_oos.p < hi)]
        if not len(g):
            continue
        side = 'alta' if lo >= 0.5 else 'queda'
        d = describe(g, side, len(lr_oos))
        p('| %.2f–%.2f | %s | %d | %.1f%% | %+.1f%% |' % (
            lo, hi, side, d['n'], d['acc'], d['pnl']))
    p('')
    p('A convicção funciona **só do lado da queda**: abaixo de 0,35 o acerto sobe para ~63%. '
      'Do lado da alta, quanto mais convicto o modelo, pior: acima de 0,65 ele acerta ~27%.')
    p('')
    p('## 3. Modelo de skew (faixa 148–188) — separado por lado')
    p('')
    p('| Lado previsto | Ops | ops/mês | Acerto | P&L | P&L/op |')
    p('|---|---:|---:|---:|---:|---:|')
    for side, cond in (('queda', ~sk.pred_up), ('alta', sk.pred_up)):
        d = describe(sk[cond], side, len(sk))
        if d:
            p('| **%s** | %d | %.1f | %.1f%% | %+.1f%% | %+.2f%% |' % (
                side, d['n'], d['ops'], d['acc'], d['pnl'], d['per']))
    d = describe(sk.assign(pred_up=False), 'queda', len(sk))
    p('| *referência: sempre short* | %d | %.1f | %.1f%% | %+.1f%% | %+.2f%% |' % (
        d['n'], d['ops'], d['acc'], d['pnl'], d['per']))
    p('')
    up = sk[sk.pred_up]
    inv = describe(up, 'queda', len(sk))
    p('Invertendo o lado da alta (vender quando o skew diz alta): %.1f%% de acerto e P&L %+.1f%%. '
      'Ou seja, o lado da alta não é apenas fraco — ele é **levemente invertido**, mas sem '
      'retorno suficiente para virar estratégia.' % (inv['acc'], inv['pnl']))
    p('')
    p('## 4. E se descartarmos o lado da alta?')
    p('')
    p('| Estratégia | Ops | ops/mês | Acerto | P&L |')
    p('|---|---:|---:|---:|---:|')

    def both_stats(g):
        pred = g.pred_up
        acc = pct((pred == (g.up == 1)).sum(), len(g))
        pnl = 100 * float(np.where(pred, g.ret, -g.ret).sum())
        return len(g), acc, pnl

    down = sk[~sk.pred_up].copy()
    vex_series = df.set_index('date')['vex']
    vmed_series = pd.Series(df.vex.rolling(60).median().shift(1).values, index=df.date)
    down['vex_today'] = down.date.map(vex_series)
    down['vex_med'] = down.date.map(vmed_series)
    down_vex = down[down.vex_today > down.vex_med]

    combos = [
        ('LR completo (os dois lados)', both_stats(lr_oos), len(lr_oos)),
        ('LR só lado da queda', (len(lr_oos[~lr_oos.pred_up]),
                                 pct((lr_oos[~lr_oos.pred_up].up == 0).sum(), len(lr_oos[~lr_oos.pred_up])),
                                 -100 * lr_oos[~lr_oos.pred_up].ret.sum()), len(lr_oos)),
        ('Skew completo (os dois lados)', both_stats(sk), len(sk)),
        ('Skew só lado da queda', (len(down), pct((down.up == 0).sum(), len(down)), -100 * down.ret.sum()), len(sk)),
        ('Skew queda + VEX acima da mediana (60d)',
         (len(down_vex), pct((down_vex.up == 0).sum(), len(down_vex)), -100 * down_vex.ret.sum()), len(sk)),
        ('Regra skew OU VEX (short-only)',
         (len(reg), pct((reg.up == 0).sum(), len(reg)), -100 * reg.ret.sum()), len(sk)),
        ('Sempre short', (len(lr_oos), pct((lr_oos.up == 0).sum(), len(lr_oos)), -100 * lr_oos.ret.sum()), len(lr_oos)),
    ]
    for name, (n, acc, pnl), base_n in combos:
        if not n:
            continue
        p('| %s | %d | %.1f | %.1f%% | %+.1f%% |' % (name, n, n / base_n * DAYS_MONTH, acc, pnl))
    p('')
    p('Descartar a alta sobe a acurácia do skew de 57,1% para 62,9%, mas **reduz o P&L** de '
      '+16,7% para +14,7%: o lado da alta acerta pouco (40,9%), porém os acertos são maiores '
      'que os erros (+0,09% médio por dia contra −0,24% do lado da queda). Filtrar mais '
      '(exigir VEX alto junto) sobe a acurácia para ~70% e derruba o P&L, porque remove '
      'justamente os dias de movimento grande.')
    p('')
    p('## 5. Mês a mês do lado da queda (skew)')
    p('')
    g = sk[~sk.pred_up].copy()
    g['m'] = pd.to_datetime(g.date).dt.to_period('M')
    p('| Mês | Ops | Acerto | P&L |')
    p('|---|---:|---:|---:|')
    for mes, row in g.groupby('m').agg(ops=('up', 'size'), acc=('up', lambda x: 100 * (1 - x.mean())),
                                       pnl=('ret', lambda x: -100 * x.sum())).iterrows():
        p('| %s | %d | %.1f%% | %+.1f%% |' % (mes, row['ops'], row['acc'], row['pnl']))
    p('')
    p('A acurácia fica entre 54% e 70% na maioria dos meses; o P&L é negativo em quatro deles '
      'e **positivo quase inteiro em outubro** (+21,6 pp), o mês do crash. Sem esse mês, o '
      'lado da queda empata.')
    p('')
    p('## 6. Conclusão')
    p('')
    p('- **Separar melhora a acurácia, não o P&L**: o lado da queda acerta 62,9% contra 57,1% '
      'do modelo completo, mas rende +14,7% contra +16,7% — os poucos acertos da alta são grandes.')
    p('- **O ganho é do viés, não do modelo**: 62,9% é só 1 pp acima de vender todo dia na mesma '
      'janela (61,9%).')
    p('- **No modelo combinado a alta é veneno**: 31,6% de acerto e −19,0%, e quanto mais '
      'convicto (p>0,65), pior (26,3%).')
    p('- **Acurácia e P&L brigam**: exigir VEX junto sobe para 70% e corta o retorno. A melhor '
      'combinação segue sendo vender nos dias de regime calmo, ~14 ops/mês, 64% de acerto.')
    p('')

    with open(OUT, 'w', encoding='utf-8') as f:
        f.write('\n'.join(w))

    d1 = describe(lr_oos[~lr_oos.pred_up], 'queda', len(lr_oos))
    d2 = describe(lr_oos[lr_oos.pred_up], 'alta', len(lr_oos))
    d3 = describe(sk[~sk.pred_up], 'queda', len(sk))
    d4 = describe(sk[sk.pred_up], 'alta', len(sk))
    print('LR   queda %d ops %.1f%% %+.1f%% | alta %d ops %.1f%% %+.1f%%' % (
        d1['n'], d1['acc'], d1['pnl'], d2['n'], d2['acc'], d2['pnl']))
    print('SKEW queda %d ops %.1f%% %+.1f%% | alta %d ops %.1f%% %+.1f%%' % (
        d3['n'], d3['acc'], d3['pnl'], d4['n'], d4['acc'], d4['pnl']))
    print('Relatório: %s' % OUT)
    return 0


if __name__ == '__main__':
    sys.exit(main())
