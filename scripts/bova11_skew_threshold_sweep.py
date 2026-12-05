#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Varredura de thresholds do skew (ATM e faixa) e análise do recorte |skew| >= 10 pp.

Responde à pergunta: se o modelo só operasse quando o skew é grande, como
ficariam os testes? Gera docs/analise_threshold_skew_atm_2026-12-05.md.

Uso:
  python3 scripts/bova11_skew_threshold_sweep.py
"""

import datetime as dt
import math
import os
import sys
from math import comb

_BASEDIR = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.join(_BASEDIR, '..')
sys.path.insert(0, _BASEDIR)

from bova11_atm_skew_backtest import (  # noqa: E402
    load_prices, collect_per_expiry, aggregate, backtest,
)
from bova11_skew_backtest import load_skew, evaluate  # noqa: E402

OUT = os.path.join(_ROOT, 'docs', 'analise_threshold_skew_atm_2026-12-05.md')
PRICES = '/tmp/bova11_daily.csv'
HISTORY = os.path.join(_ROOT, 'history', 'bova11_skew_history.json')

THRESHOLDS = [0, 3, 5, 7, 10, 15]


def wilson(k, n, z=1.96):
    """Intervalo de confiança de Wilson para uma proporção."""
    if n == 0:
        return float('nan'), float('nan')
    ph = k / n
    den = 1 + z * z / n
    centre = ph + z * z / (2 * n)
    half = z * math.sqrt(ph * (1 - ph) / n + z * z / (4 * n * n))
    return (centre - half) / den, (centre + half) / den


def p_one_sided(k, n):
    """P(X >= k) sob H0: p = 0.5."""
    return sum(comb(n, i) for i in range(k, n + 1)) / 2 ** n


def pnl(row):
    """Resultado percentual da operação (comprado na alta, vendido na baixa)."""
    return -row['move'] if row['signal'] == 'baixa' else row['move']


def bucket_stats(rows, t):
    g = [r for r in rows if r['hit'] is not None and abs(r['skew']) >= t]
    if not g:
        return None
    hits = sum(1 for r in g if r['hit'])
    rets = [pnl(r) for r in g]
    lo, hi = wilson(hits, len(g))
    dn = [r for r in g if r['signal'] == 'baixa']
    up = [r for r in g if r['signal'] == 'alta']
    return {
        't': t, 'rows': g, 'n': len(g), 'hits': hits,
        'acc': 100.0 * hits / len(g), 'lo': 100 * lo, 'hi': 100 * hi,
        'dn_hits': sum(1 for r in dn if r['hit']), 'dn_n': len(dn),
        'up_hits': sum(1 for r in up if r['hit']), 'up_n': len(up),
        'mean': sum(rets) / len(rets), 'total': sum(rets),
        'median': sorted(rets)[len(rets) // 2] if len(rets) % 2 else
                  (sorted(rets)[len(rets) // 2 - 1] + sorted(rets)[len(rets) // 2]) / 2,
    }


def sweep_table(w, rows, label):
    w('### %s' % label)
    w('')
    w('| Filtro | Dias | Acertos | Acurácia | IC 95% | Queda | Alta | Retorno médio | Retorno total |')
    w('|---|---:|---:|---:|---|---:|---:|---:|---:|')
    for t in THRESHOLDS:
        b = bucket_stats(rows, t)
        if not b:
            continue
        w('| \\|skew\\| ≥ %d pp | %d | %d | %.1f%% | %.1f–%.1f%% | %d/%d | %d/%d | %+.2f%% | %+.1f%% |' % (
            t, b['n'], b['hits'], b['acc'], b['lo'], b['hi'],
            b['dn_hits'], b['dn_n'], b['up_hits'], b['up_n'], b['mean'], b['total']))
    w('')


def main():
    prices = load_prices(PRICES)
    atm = backtest(aggregate(collect_per_expiry(prices), 'interp', 'mean')[0], prices)
    rng = evaluate(load_skew(HISTORY), prices)

    b10 = bucket_stats(atm, 10)
    b10r = bucket_stats(rng, 10)
    days = b10['rows']
    rets = [pnl(r) for r in days]
    months = (days[-1]['date'] - days[0]['date']).days / 30.44

    # concentração do resultado
    worst_date = max(range(len(days)), key=lambda i: abs(rets[i]))
    rest = [r for i, r in enumerate(rets) if i != worst_date]
    contrib = rets[worst_date]

    w = []
    p = w.append

    p('# Recorte |skew| ≥ 10 pp — como ficariam os testes')
    p('')
    p('Gerado em %s · base: skew ATM interpolado (média entre vencimentos) e '
      'skew da faixa 148–188 · preço `BOVA11.SA`.' %
      dt.datetime.now().strftime('%d/%m/%Y %H:%M'))
    p('')
    p('Reproduzir: `.venv/bin/python scripts/bova11_skew_threshold_sweep.py`')
    p('')
    p('## Regra filtrada')
    p('')
    p('Só entra no teste o dia em que **|skew ATM| ≥ 10 pp**; a direção continua vindo do sinal: '
      'skew positivo → aposta na queda; negativo → aposta na alta. Entrada no fechamento do dia D, '
      'saída no fechamento do pregão seguinte.')
    p('')
    p('## Os %d dias que passam no filtro' % b10['n'])
    p('')
    p('| Dia | Skew ATM | Sinal | Movimento seguinte | Resultado | P&L da operação |')
    p('|---|---:|---|---:|---|---:|')
    for r in days:
        p('| %s | %+.2f | %s | %+.2f%% | %s | %+.2f%% |' % (
            r['date'].strftime('%d/%m'), r['skew'], r['signal'].upper(), r['move'],
            'ACERTO' if r['hit'] else 'ERRO', pnl(r)))
    p('')
    p('| Métrica | Valor |')
    p('|---|---:|')
    p('| Operações | %d em %.1f meses (%.1f/mês) |' % (
        b10['n'], months, b10['n'] / months if months else 0))
    p('| Acertos | **%d/%d = %.1f%%** (IC 95%%: %.1f–%.1f%%) |' % (
        b10['hits'], b10['n'], b10['acc'], b10['lo'], b10['hi']))
    p('| Acertos quando apontou queda | %d/%d = %.1f%% |' % (
        b10['dn_hits'], b10['dn_n'], 100.0 * b10['dn_hits'] / b10['dn_n']))
    p('| Acertos quando apontou alta | %d/%d = %.1f%% |' % (
        b10['up_hits'], b10['up_n'], 100.0 * b10['up_hits'] / b10['up_n']))
    p('| Retorno médio por operação | %+.2f%% (mediana %+.2f%%) |' % (b10['mean'], b10['median']))
    p('| Retorno acumulado | %+.1f%% |' % b10['total'])
    p('| Sem o dia %s | %+.1f%% em %d operações |' % (
        days[worst_date]['date'].strftime('%d/%m'), sum(rest), len(rest)))
    p('')
    p('**Concentração:** o dia %s responde por **%+.1f pp de %+.1f pp** do resultado acumulado '
      '(%.0f%% do total). Os outros %d dias somam %+.1f pp.' % (
          days[worst_date]['date'].strftime('%d/%m'), contrib, b10['total'],
          100.0 * abs(contrib) / abs(b10['total']) if b10['total'] else 0,
          len(rest), sum(rest)))
    p('')
    p('## Varredura de thresholds')
    p('')
    p('A acurácia sobe conforme o filtro aperta — mas o número de dias despenca. '
      'É o formato clássico de recorte escolhido depois de ver o resultado.')
    p('')
    sweep_table(p, atm, 'Skew ATM')
    sweep_table(p, rng, 'Skew da faixa 148–188')
    p('## O mesmo threshold em outra definição de skew')
    p('')
    p('| Definição | Dias | Acertos | Acurácia | IC 95% | Retorno médio | Retorno total |')
    p('|---|---:|---:|---:|---|---:|---:|')
    p('| ATM | %d | %d | %.1f%% | %.1f–%.1f%% | %+.2f%% | %+.1f%% |' % (
        b10['n'], b10['hits'], b10['acc'], b10['lo'], b10['hi'], b10['mean'], b10['total']))
    p('| Faixa 148–188 | %d | %d | %.1f%% | %.1f–%.1f%% | %+.2f%% | %+.1f%% |' % (
        b10r['n'], b10r['hits'], b10r['acc'], b10r['lo'], b10r['hi'], b10r['mean'], b10r['total']))
    p('')
    a10 = {r['date'] for r in days}
    r10 = {r['date'] for r in b10r['rows']}
    p('Os dois conjuntos se sobrepõem em **%d dias de %d/%d** — o rótulo "≥ 10 pp" não '
      'identifica os mesmos pregões nas duas definições.' % (len(a10 & r10), len(a10), len(r10)))
    p('')
    p('## Teste estatístico do recorte')
    p('')
    pv1 = p_one_sided(b10['hits'], b10['n'])
    pv2 = 2 * pv1
    n_looks = len(THRESHOLDS) * 2
    p('| Item | Valor |')
    p('|---|---:|')
    p('| Acurácia observada | %.1f%% (%d/%d) |' % (b10['acc'], b10['hits'], b10['n']))
    p('| IC 95%% (Wilson) | %.1f–%.1f%% |' % (b10['lo'], b10['hi']))
    p('| p unilateral vs. 50%% | %.3f |' % pv1)
    p('| p bilateral | %.3f |' % pv2)
    p('| p ajustado por %d recortes testados (Bonferroni) | %.2f |' % (n_looks, min(1.0, pv1 * n_looks)))
    p('')
    p('O p unilateral de %.3f passaria num teste ingênuo de 5%%, mas o filtro foi escolhido '
      '**depois** de olhar %d recortes (6 thresholds × 2 definições), e a correção devolve '
      'p≈%.2f. Além disso, o IC vai de %.0f%% a %.0f%%: com 8 dias não dá para separar '
      '"moeda justa" de "quase infalível".' % (
          pv1, n_looks, min(1.0, pv1 * n_looks), b10['lo'], b10['hi']))
    p('')
    p('## Quantos testes seriam necessários')
    p('')
    p('Mantendo a acurácia observada de 87,5%, o IC de 95% encolhe assim:')
    p('')
    p('| Operações | Acertos (87,5%) | IC 95% | Leitura |')
    p('|---:|---:|---|---|')
    for n_test in (8, 16, 20, 32, 40):
        k = round(0.875 * n_test)
        lo, hi = wilson(k, n_test)
        leitura = 'IC inclui 50%' if lo <= 0.5 else (
            'piso acima de 50%, margem apertada' if lo < 0.6 else 'piso confortável')
        p('| %d | %d | %.1f–%.1f%% | %s |' % (n_test, k, 100 * lo, 100 * hi, leitura))
    p('')
    p('No ritmo de %.1f operação por mês, chegar a 20 operações leva %.0f meses e a 40 leva '
      '%.0f meses — quase todo o histórico que já existe.' % (
          b10['n'] / months if months else 0, 20 / (b10['n'] / months) if months else 0,
          40 / (b10['n'] / months) if months else 0))
    p('')
    p('## Como testar isso de forma honesta')
    p('')
    p('1. **Pré-registrar a regra** antes de olhar o resultado: `|skew ATM| ≥ 10 pp`, direção '
      'pelo sinal, entrada no fechamento, saída no fechamento seguinte, tamanho fixo.')
    p('2. **Rodar para frente**, sem reajustar o threshold: cada dia que passa no filtro vira '
      'uma operação registrada (data, skew, direção, P&L).')
    p('3. **Medir três coisas**: acurácia de direção, P&L médio por operação e P&L acumulado — '
      'porque acertar 7 de 8 com 6 movimentos abaixo de 1,5% não paga o risco de um erro grande.')
    p('4. **Fixar o critério de sucesso antes**: por exemplo, IC 95% da acurácia inteiramente '
      'acima de 50% depois de 20 operações, e P&L acumulado positivo sem depender de um único dia.')
    p('5. **Testar o inverso**: se a regra só funciona porque capturou 23/10 (queda de 14,5%), '
      'rodar o mesmo filtro com o sinal invertido e ver quanto do resultado sobrevive — se a '
      'diferença for pequena, o filtro não está medindo o que parece.')
    p('')
    p('## Conclusão')
    p('')
    p('- O recorte `|skew ATM| ≥ 10 pp` tem **87,5%% de acerto em 8 operações**, mas o retorno é '
      'dominado por um único dia de crash e o IC 95%% é largo (%.0f–%.0f%%).' % (
          b10['lo'], b10['hi']))
    p('- Com o mesmo threshold na definição da faixa, a acurácia cai para %.1f%% e o retorno '
      'médio para %+.2f%% — sinal de que o 87,5%% é frágil, não uma propriedade do modelo.' % (
          b10r['acc'], b10r['mean']))
    p('- O filtro não "conserta" o modelo: ele reduz a amostra até o ponto em que qualquer '
      'resultado parece bom. O teste válido é prospectivo e com a regra congelada.')
    p('')

    with open(OUT, 'w', encoding='utf-8') as f:
        f.write('\n'.join(w))

    print('>=10pp ATM: %d/%d = %.1f%% | IC %.1f-%.1f%% | ret medio %+.2f%% total %+.1f%%' % (
        b10['hits'], b10['n'], b10['acc'], b10['lo'], b10['hi'], b10['mean'], b10['total']))
    print('>=10pp faixa: %d/%d = %.1f%% | ret medio %+.2f%% total %+.1f%%' % (
        b10r['hits'], b10r['n'], b10r['acc'], b10r['mean'], b10r['total']))
    print('p unilateral %.3f | ajustado %.2f' % (pv1, min(1.0, pv1 * n_looks)))
    print('Relatório: %s' % OUT)
    return 0


if __name__ == '__main__':
    sys.exit(main())
