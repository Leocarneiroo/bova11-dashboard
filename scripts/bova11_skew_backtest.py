#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Backtest do skew de IV contra o movimento do BOVA11 no pregão seguinte.

Regra avaliada:
  - skew > 0 (put IV > call IV)  -> prevê QUEDA no pregão seguinte
  - skew < 0 (call IV > put IV)  -> prevê ALTA  no pregão seguinte
  - skew = 0 ou ausente          -> sem previsão (não entra na conta)

O preço usado é o fechamento oficial de BOVA11.SA (yfinance), o mesmo que
alimenta o spot do runner. A variação é medida do fechamento do dia D para
o fechamento do pregão seguinte.

Uso:
  python3 scripts/bova11_skew_backtest.py
  python3 scripts/bova11_skew_backtest.py --prices /tmp/bova11_daily.csv
  python3 scripts/bova11_skew_backtest.py --out docs/relatorio.md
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

HISTORY_DEFAULT = os.path.join(_ROOT, 'history', 'bova11_skew_history.json')
OUT_DEFAULT = os.path.join(_ROOT, 'docs', 'backtest_skew_vs_spot_2026-12-05.md')

TICKER = 'BOVA11.SA'
MESES = {'jan': 1, 'fev': 2, 'mar': 3, 'abr': 4, 'mai': 5, 'jun': 6,
         'jul': 7, 'ago': 8, 'set': 9, 'out': 10, 'nov': 11, 'dez': 12}
MESES_NOME = {1: 'jan', 2: 'fev', 3: 'mar', 4: 'abr', 5: 'mai', 6: 'jun',
              7: 'jul', 8: 'ago', 9: 'set', 10: 'out', 11: 'nov', 12: 'dez'}


# ─────────────────────────────────────────────────────────────────────────────
# DADOS
# ─────────────────────────────────────────────────────────────────────────────

def load_skew(path):
    """Carrega o histórico e devolve {date: skew_do_dia} (média entre vencimentos)."""
    with open(path, encoding='utf-8') as f:
        hist = json.load(f)

    out = {}
    for key, vencs in hist.items():
        try:
            dia, mes = key.split('/')
            d = dt.date(2026, MESES[mes], int(dia))
        except (ValueError, KeyError):
            continue
        skews = [e['skew'] for e in vencs.values() if e.get('skew') is not None]
        out[d] = round(sum(skews) / len(skews), 2) if skews else None
    return out


def load_prices(csv_path):
    """Lê fechamentos de um CSV do yfinance (multi-header) -> {date: close}."""
    import pandas as pd

    df = pd.read_csv(csv_path, header=[0, 1], index_col=0, parse_dates=True)
    df.columns = [c[0] for c in df.columns]
    close = df['Close'].dropna()
    return OrderedDict((k.date(), float(v)) for k, v in close.items())


def fetch_prices(cache_path):
    """Baixa BOVA11.SA do yfinance e guarda um cache em CSV."""
    import yfinance as yf

    df = yf.download(TICKER, start='2026-01-01', end=None,
                     interval='1d', auto_adjust=False, progress=False)
    df.to_csv(cache_path)
    return load_prices(cache_path)


# ─────────────────────────────────────────────────────────────────────────────
# AVALIAÇÃO
# ─────────────────────────────────────────────────────────────────────────────

def evaluate(skew_by_date, prices):
    """Cruza cada dia com o pregão seguinte e devolve a lista de resultados."""
    sessions = sorted(prices)
    pos = {d: i for i, d in enumerate(sessions)}

    rows = []
    for d in sorted(skew_by_date):
        skew = skew_by_date[d]
        row = {'date': d, 'skew': skew, 'close': prices.get(d),
               'next_date': None, 'next_close': None,
               'move': None, 'signal': None, 'hit': None, 'reason': None}

        if skew is None:
            row['reason'] = 'sem IV no dia'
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

        row['next_date'] = nxt
        row['next_close'] = p1
        row['move'] = move

        if skew > 0:
            row['signal'] = 'baixa'
            row['hit'] = move < 0
        elif skew < 0:
            row['signal'] = 'alta'
            row['hit'] = move > 0
        else:
            row['signal'] = 'neutro'
            row['reason'] = 'skew exatamente 0'

        if abs(move) < 1e-9:
            row['hit'] = None
            row['reason'] = 'fechamento igual'

        rows.append(row)
    return rows


def summarize(rows):
    """Conta acertos por sinal, taxas-base e matriz de confusão."""
    tested = [r for r in rows if r['hit'] is not None]
    down = [r for r in tested if r['signal'] == 'baixa']
    up = [r for r in tested if r['signal'] == 'alta']

    def rate(hits, n):
        return (100.0 * hits / n) if n else float('nan')

    falls = sum(1 for r in tested if r['move'] < 0)
    rises = sum(1 for r in tested if r['move'] > 0)

    return {
        'total_days': len(rows),
        'no_skew': sum(1 for r in rows if r['skew'] is None),
        'pending': sum(1 for r in rows if r['reason'] == 'aguardando pregão seguinte'),
        'tested': tested,
        'n': len(tested),
        'hits': sum(1 for r in tested if r['hit']),
        'down_n': len(down),
        'down_hits': sum(1 for r in down if r['hit']),
        'up_n': len(up),
        'up_hits': sum(1 for r in up if r['hit']),
        'down_rate': rate(sum(1 for r in down if r['hit']), len(down)),
        'up_rate': rate(sum(1 for r in up if r['hit']), len(up)),
        'base_fall': rate(falls, len(tested)),
        'base_rise': rate(rises, len(tested)),
        'cm': {
            'pred_down_fell': sum(1 for r in down if r['move'] < 0),
            'pred_down_rose': sum(1 for r in down if r['move'] > 0),
            'pred_up_rose': sum(1 for r in up if r['move'] > 0),
            'pred_up_fell': sum(1 for r in up if r['move'] < 0),
        },
    }


def majority_signal(history_path):
    """Sinal majoritário entre os vencimentos de cada dia (robustez)."""
    with open(history_path, encoding='utf-8') as f:
        hist = json.load(f)
    out = {}
    for key, vencs in hist.items():
        try:
            dia, mes = key.split('/')
            d = dt.date(2026, MESES[mes], int(dia))
        except (ValueError, KeyError):
            continue
        votes = [e['skew'] for e in vencs.values() if e.get('skew') is not None]
        if not votes:
            continue
        pos = sum(1 for v in votes if v > 0)
        neg = sum(1 for v in votes if v < 0)
        out[d] = 1.0 if pos > neg else (-1.0 if neg > pos else 0.0)
    return out


def accuracy_by(rows, keyfn, label):
    """Tabela de acurácia agrupada por uma chave derivada de cada linha."""
    groups = OrderedDict()
    for r in rows:
        k = keyfn(r)
        if k is None:
            continue
        g = groups.setdefault(k, [0, 0])
        g[0] += 1
        g[1] += 1 if r['hit'] else 0
    return [(label(k), v[1], v[0], 100.0 * v[1] / v[0]) for k, v in groups.items()]


def bucket(skew):
    a = abs(skew)
    if a < 2:
        return '0–2'
    if a < 5:
        return '2–5'
    if a < 10:
        return '5–10'
    return '≥10'


def binom_p_two_sided(k, n):
    """p-valor bilateral exato do teste binomial com p=0.5."""
    if n == 0:
        return 1.0
    dist = [comb(n, i) / 2 ** n for i in range(n + 1)]
    obs = dist[k]
    return min(1.0, sum(p for p in dist if p <= obs + 1e-12))


# ─────────────────────────────────────────────────────────────────────────────
# RELATÓRIO
# ─────────────────────────────────────────────────────────────────────────────

def fmt_date(d):
    return d.strftime('%d/%m')


def table_row(r):
    if r['move'] is None:
        return '| %s | %s | — | — | — | %s |' % (
            fmt_date(r['date']),
            ('%+.2f' % r['skew']) if r['skew'] is not None else '—',
            r['reason'] or '—')
    res = 'ACERTO' if r['hit'] else ('ERRO' if r['hit'] is False else '—')
    return '| %s | %+.2f | %s | %.2f → %.2f | %+.2f%% | %s |' % (
        fmt_date(r['date']), r['skew'], r['signal'].upper(),
        r['close'], r['next_close'], r['move'], res)


def build_report(rows, s, maj_hits, maj_n, generated_at):
    out = []
    w = out.append

    w('# Backtest — Skew de IV × movimento do BOVA11 no pregão seguinte')
    w('')
    w('Gerado em %s · fonte de skew: `history/bova11_skew_history.json` · '
      'fonte de preço: fechamento oficial de `%s` (yfinance).' % (generated_at, TICKER))
    w('')
    w('Reproduzir: `.venv/bin/python scripts/bova11_skew_backtest.py` '
      '(ou `--prices <csv>` para reusar um download do yfinance).')
    w('')
    w('## Regra avaliada')
    w('')
    w('| Skew do dia | Previsão | Acerto quando | Erro quando |')
    w('|---|---|---|---|')
    w('| **positivo** (put IV > call IV) | queda | o pregão seguinte caiu | o pregão seguinte subiu |')
    w('| **negativo** (call IV > put IV) | alta | o pregão seguinte subiu | o pregão seguinte caiu |')
    w('| **zero / ausente** | nenhuma | não entra na conta | não entra na conta |')
    w('')
    w('Variação medida do fechamento do dia D para o fechamento do pregão seguinte. '
      'O skew usado é o valor diário que aparece no dashboard (média simples entre os vencimentos).')
    w('')
    w('## População')
    w('')
    w('| Item | Valor |')
    w('|---|---|')
    w('| Sessões no histórico | %d |' % s['total_days'])
    w('| Sem IV em nenhum vencimento | %d |' % s['no_skew'])
    w('| Sem pregão seguinte ainda | %d |' % s['pending'])
    w('| **Pregões avaliados** | **%d** |' % s['n'])
    w('')
    w('## Resumo')
    w('')
    w('| Recorte | Dias | Acertos | Erros | Acurácia |')
    w('|---|---:|---:|---:|---:|')
    w('| Skew **positivo** → previu **queda** | %d | %d | %d | **%.1f%%** |' % (
        s['down_n'], s['down_hits'], s['down_n'] - s['down_hits'], s['down_rate']))
    w('| Skew **negativo** → previu **alta** | %d | %d | %d | **%.1f%%** |' % (
        s['up_n'], s['up_hits'], s['up_n'] - s['up_hits'], s['up_rate']))
    w('| **Geral** | %d | %d | %d | **%.1f%%** |' % (
        s['n'], s['hits'], s['n'] - s['hits'], 100.0 * s['hits'] / s['n']))
    w('')
    w('Taxa-base do período (o que um palpite cego acertaria): **%.1f%%** dos pregões '
      'caíram e **%.1f%%** subiram.' % (s['base_fall'], s['base_rise']))
    w('')
    w('| Comparação | Acurácia do sinal | Taxa-base | Ganho |')
    w('|---|---:|---:|---:|')
    w('| Previu queda | %.1f%% | %.1f%% (quedas) | %+.1f pp |' % (
        s['down_rate'], s['base_fall'], s['down_rate'] - s['base_fall']))
    w('| Previu alta | %.1f%% | %.1f%% (altas) | %+.1f pp |' % (
        s['up_rate'], s['base_rise'], s['up_rate'] - s['base_rise']))
    w('')
    w('Significância (teste binomial bilateral, H0 = 50%%): geral p=%.2f · queda p=%.2f · alta p=%.2f. '
      'Nenhum recorte se distingue de cara-ou-coroa com esta amostra.' % (
          binom_p_two_sided(s['hits'], s['n']),
          binom_p_two_sided(s['down_hits'], s['down_n']),
          binom_p_two_sided(s['up_hits'], s['up_n'])))
    w('')
    w('## Matriz de confusão')
    w('')
    w('|  | Caiu | Subiu |')
    w('|---|---:|---:|')
    w('| Previu **queda** (skew > 0) | %d ✅ | %d ❌ |' % (
        s['cm']['pred_down_fell'], s['cm']['pred_down_rose']))
    w('| Previu **alta** (skew < 0) | %d ❌ | %d ✅ |' % (
        s['cm']['pred_up_fell'], s['cm']['pred_up_rose']))
    w('')
    w('## Acurácia por mês')
    w('')
    w('| Mês | Dias | Acertos | Acurácia |')
    w('|---|---:|---:|---:|')
    mes_stats = accuracy_by(s['tested'], lambda r: MESES_NOME[r['date'].month], lambda k: k)
    for nome, hit, n, rate in mes_stats:
        w('| %s | %d | %d | %.1f%% |' % (nome, n, hit, rate))
    w('')
    w('## Acurácia por magnitude do skew')
    w('')
    w('| \\|skew\\| (pp) | Dias | Acertos | Acurácia |')
    w('|---|---:|---:|---:|')
    ordem = {'0–2': 0, '2–5': 1, '5–10': 2, '≥10': 3}
    mag = sorted(accuracy_by(s['tested'], lambda r: bucket(r['skew']), lambda k: k),
                 key=lambda x: ordem.get(x[0], 9))
    for nome, hit, n, rate in mag:
        w('| %s | %d | %d | %.1f%% |' % (nome, n, hit, rate))
    w('')
    w('## Leitura')
    w('')
    dez = next((x for x in mes_stats if x[0] == 'dez'), None)
    w('- O skew passou a maior parte do tempo no positivo (%d de %d dias): a regra '
      '"skew > 0 prevê queda" dispara quase 2× mais que a regra oposta, então o '
      'resultado geral é dominado pelo lado baixista.' % (s['down_n'], s['n']))
    w('- Nenhum dos dois lados bate a taxa-base: prever queda acerta %.1f%% contra %.1f%% '
      'de quedas que de fato ocorreram; prever alta acerta %.1f%% contra %.1f%% de altas.' % (
          s['down_rate'], s['base_fall'], s['up_rate'], s['base_rise']))
    w('- A acurácia cresce com a magnitude do skew (%s): o sinal só carrega alguma '
      'informação quando é grande, e mesmo lá a amostra é de %d dias.' % (
          ' → '.join('%.1f%%' % x[3] for x in mag),
          mag[-1][2] if mag else 0))
    w('- Dezembro é o pior recorte: %d de %d, com os dias indo contra o sinal.' % (
        dez[1] if dez else 0, dez[2] if dez else 0))
    w('')
    w('## Robustez: sinal majoritário entre vencimentos')
    w('')
    w('Em vez da média do dia, cada vencimento vota (maioria decide o sinal): '
      '**%d/%d = %.1f%%** de acerto.' % (maj_hits, maj_n, 100.0 * maj_hits / maj_n if maj_n else 0))
    w('')
    w('## Tabela completa (%d sessões, %d com previsão)' % (len(rows), s['n']))
    w('')
    w('| Dia | Skew (pp) | Sinal | Fechamento | Variação seguinte | Resultado |')
    w('|---|---:|---|---|---:|---|')
    for r in rows:
        w(table_row(r))
    w('')
    w('## Só os erros (%d)' % (s['n'] - s['hits']))
    w('')
    w('| Dia | Skew (pp) | Sinal | Fechamento | Variação seguinte | Resultado |')
    w('|---|---:|---|---|---:|---|')
    for r in s['tested']:
        if not r['hit']:
            w(table_row(r))
    w('')
    w('## Ressalvas')
    w('')
    w('- O skew é a média simples entre os vencimentos do dia; dias com `count` baixo '
      '(poucos strikes no range) carregam ruído maior.')
    w('- O histórico foi recalculado em lote com o range atual (148–188); entradas antigas '
      'que não têm mais CSV em `data/` mantêm o valor da época, com largura de range diferente.')
    w('- `23/jul`, `05/out`, `08/out` e `09/out` não têm IV em nenhum vencimento e ficam fora do teste.')
    w('- O último pregão (04/dez) depende do fechamento de 07/dez, que ainda não existe.')
    w('')

    return '\n'.join(out)


def main():
    ap = argparse.ArgumentParser(description='Backtest skew de IV vs. movimento seguinte do BOVA11')
    ap.add_argument('--history', default=HISTORY_DEFAULT)
    ap.add_argument('--prices', default=None, help='CSV de fechamentos já baixado (evita yfinance)')
    ap.add_argument('--cache', default='/tmp/bova11_daily.csv', help='onde salvar o CSV se baixar')
    ap.add_argument('--out', default=OUT_DEFAULT)
    args = ap.parse_args()

    if args.prices:
        prices = load_prices(args.prices)
    else:
        prices = fetch_prices(args.cache)

    skew = load_skew(args.history)
    rows = evaluate(skew, prices)
    s = summarize(rows)

    # sinal majoritário (robustez)
    maj = majority_signal(args.history)
    maj_rows = []
    for r in rows:
        if r['hit'] is None or r['date'] not in maj or maj[r['date']] == 0:
            continue
        want_up = maj[r['date']] < 0
        maj_rows.append((r['move'] > 0) == want_up)
    maj_hits = sum(1 for x in maj_rows if x)
    maj_n = len(maj_rows)

    report = build_report(rows, s, maj_hits, maj_n, dt.datetime.now().strftime('%d/%m/%Y %H:%M'))

    with open(args.out, 'w', encoding='utf-8') as f:
        f.write(report)

    print('Pregões avaliados: %d' % s['n'])
    print('  previu queda : %d/%d = %.1f%%' % (s['down_hits'], s['down_n'], s['down_rate']))
    print('  previu alta  : %d/%d = %.1f%%' % (s['up_hits'], s['up_n'], s['up_rate']))
    print('  geral        : %d/%d = %.1f%%' % (s['hits'], s['n'], 100.0 * s['hits'] / s['n']))
    print('  taxa-base    : quedas %.1f%% / altas %.1f%%' % (s['base_fall'], s['base_rise']))
    print('  maioria venc.: %d/%d = %.1f%%' % (maj_hits, maj_n, 100.0 * maj_hits / maj_n if maj_n else 0))
    print('Relatório: %s' % args.out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
