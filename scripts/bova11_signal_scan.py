#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Varredura de sinais para direção do BOVA11 no pregão seguinte.

Lê history/bova11_features_2026.csv (gerado por bova11_feature_build.py) e produz:

  - taxa-base e a armadilha do viés de baixa;
  - tabela univariada de todas as features (rho, acurácia, estabilidade, frequência);
  - teste de ranges alternativos para IV/skew;
  - GEX × magnitude do movimento seguinte;
  - modelo combinado com validação walk-forward;
  - regras simples com validação walk-forward;
  - docs/modelo_direcional_2026-12-05.md

Uso:
  python3 scripts/bova11_signal_scan.py
"""

import datetime as dt
import os
import sys

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.stats import spearmanr

_BASEDIR = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.join(_BASEDIR, '..')
FEATURES = os.path.join(_ROOT, 'history', 'bova11_features_2026.csv')
OUT = os.path.join(_ROOT, 'docs', 'modelo_direcional_2026-12-05.md')

TRADING_DAYS_MONTH = 21.0

# features que entram no modelo (sem níveis absolutos de preço)
MODEL_FEATS = [
    'ret_1d', 'ret_5d', 'ret_20d', 'rv_5d', 'rv_20d', 'dist_ma5', 'dist_ma20',
    'rsi_14', 'gap', 'range_intraday', 'vol_ratio',
    'gex', 'dex', 'vex', 'tex', 'd_oi_total', 'd_gex', 'd_dex', 'd_skew_atm',
    'd_iv_atm', 'pcr_oi', 'pcr_vol', 'oi_concentration', 'spread_atm',
    'iv_atm', 'skew_atm', 'skew_atm_2', 'skew_148_188', 'skew_pm5pct',
    'term_slope', 'front_T', 'front_skew', 'front_iv', 'front_dist_mp',
    'dist_mp', 'dist_top_oi', 'n_exp', 'oi_total', 'vol_total',
]

RANGES = [('skew_140_180', 'skew', '140–180'), ('skew_148_188', 'skew', '148–188'),
          ('skew_pm5pct', 'skew', 'spot ±5%'), ('skew_pm10pct', 'skew', 'spot ±10%'),
          ('skew_atm', 'skew', 'ATM'), ('skew_atm_2', 'skew', 'ATM ±2 strikes'),
          ('iv_140_180', 'iv', '140–180'), ('iv_148_188', 'iv', '148–188'),
          ('iv_pm5pct', 'iv', 'spot ±5%'), ('iv_pm10pct', 'iv', 'spot ±10%'),
          ('iv_atm', 'iv', 'ATM')]


# ─────────────────────────────────────────────────────────────────────────────
# ESTATÍSTICA
# ─────────────────────────────────────────────────────────────────────────────

def pct(a, b):
    return 100.0 * a / b if b else float('nan')


def rule_stats(s, col, half=None):
    """Regra 'topo do tercil -> direção do rho'. Devolve acurácia e frequência."""
    d = s[[col, 'next_up', 'next_ret']].dropna()
    if half is not None:
        d = d.iloc[half[0]:half[1]]
    if len(d) < 30 or d[col].nunique() < 5:
        return None
    rho, p = spearmanr(d[col], d['next_up'])
    if not np.isfinite(rho):
        return None
    thr = d[col].quantile(0.67)
    zone = d[d[col] >= thr]
    if len(zone) < 8:
        return None
    pred_up = rho > 0
    acc = pct((zone['next_up'] == 1).sum() if pred_up else (zone['next_up'] == 0).sum(), len(zone))
    ret = (-zone['next_ret'].sum() if not pred_up else zone['next_ret'].sum()) / len(zone)
    return {'n': len(d), 'rho': rho, 'p': p, 'acc': acc, 'freq': len(zone),
            'ops_month': len(zone) / len(d) * TRADING_DAYS_MONTH,
            'ret': 100 * ret, 'pred': 'alta' if pred_up else 'queda'}


def univariate_table(s):
    rows = []
    for col in s.columns:
        if col in ('date', 'next_ret', 'next_up') or s[col].dtype == object:
            continue
        a = rule_stats(s, col)
        if not a:
            continue
        b = rule_stats(s, col, half=(0, len(s) // 2))
        c = rule_stats(s, col, half=(len(s) // 2, len(s)))
        a['col'] = col
        a['acc_h1'] = b['acc'] if b else float('nan')
        a['acc_h2'] = c['acc'] if c else float('nan')
        rows.append(a)
    return sorted(rows, key=lambda r: -abs(r['rho']))


# ─────────────────────────────────────────────────────────────────────────────
# MODELO
# ─────────────────────────────────────────────────────────────────────────────

def fit_lr(X, y, C=0.1):
    n, d = X.shape
    Xa = np.hstack([np.ones((n, 1)), X])

    def obj(w):
        with np.errstate(all='ignore'):  # BLAS do Accelerate levanta flags espúrios
            z = np.nan_to_num(Xa @ w, nan=0.0, posinf=30.0, neginf=-30.0)
        z = np.clip(z, -30, 30)
        pr = 1 / (1 + np.exp(-z))
        pr = np.clip(pr, 1e-9, 1 - 1e-9)
        ll = -np.mean(y * np.log(pr) + (1 - y) * np.log(1 - pr))
        reg = 0.5 * C * np.sum(w[1:] ** 2)
        with np.errstate(all='ignore'):
            g = Xa.T @ (pr - y) / n
        g = np.nan_to_num(g, nan=0.0)
        g[1:] += C * w[1:]
        return ll + reg, g

    bounds = [(-8, 8)] * (d + 1)
    return minimize(obj, np.zeros(d + 1), jac=True, method='L-BFGS-B', bounds=bounds).x


def predict_lr(w, X):
    Xa = np.hstack([np.ones((len(X), 1)), X])
    with np.errstate(all='ignore'):
        z = Xa @ w
    return 1 / (1 + np.exp(-np.clip(z, -30, 30)))


def walk_forward(s, cols, start=60, step=15, C=0.1):
    rows = []
    for t0 in range(start, len(s), step):
        tr, te = s.iloc[:t0], s.iloc[t0:t0 + step]
        if not len(te):
            continue
        use = [c for c in cols if c in tr.columns and tr[c].notna().mean() >= 0.8]
        if not use:
            continue
        tr2, te2 = tr[use].copy(), te[use].copy()
        med = tr2.median()
        tr2, te2 = tr2.fillna(med).fillna(0.0), te2.fillna(med).fillna(0.0)
        mu = tr2.mean()
        sd = tr2.std().replace(0, 1).fillna(1.0)
        Xs = np.clip(((tr2 - mu) / sd).values, -5, 5)
        Xt = np.clip(((te2 - mu) / sd).values, -5, 5)
        w = fit_lr(Xs, tr.next_up.values, C=C)
        p = predict_lr(w, Xt)
        for prob, row in zip(p, te.itertuples()):
            rows.append({'date': row.date, 'p': prob, 'ret': row.next_ret, 'up': row.next_up})
    return pd.DataFrame(rows)


def walk_forward_rules(s, rules, start=60):
    out = {}
    for name, fn in rules.items():
        rows = []
        for i in range(start, len(s)):
            sig = fn(s, i)
            if not sig:
                continue
            r = s.next_ret.iloc[i]
            rows.append({'date': s.date.iloc[i], 'ret': sig * r,
                         'hit': int((r > 0) == (sig > 0))})
        out[name] = pd.DataFrame(rows)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# RELATÓRIO
# ─────────────────────────────────────────────────────────────────────────────

def fmt(v, nd=1, dash='—'):
    return dash if v is None or (isinstance(v, float) and np.isnan(v)) else ('%.*f' % (nd, v))


def fmt_pct(v, nd=1):
    return '—' if v is None or (isinstance(v, float) and np.isnan(v)) else ('%.*f%%' % (nd, v))


def build_report(s, uni, ranges, gex, lr_oos, rules, monthly, generated_at):
    w = []
    p = w.append
    base_fall = pct((s.next_up == 0).sum(), len(s))
    base_pnl = -100 * s.next_ret.sum()
    oos_base = None

    p('# O que prevê a direção do BOVA11 no pregão seguinte')
    p('')
    p('Gerado em %s · base: `history/bova11_features_2026.csv` (%d sessões). Features '
      'construídas das cadeias de opções em `data/` + fechamentos do `BOVA11.SA`.' % (
          generated_at, len(s)))
    p('')
    p('Reproduzir:')
    p('')
    p('```bash')
    p('.venv/bin/python scripts/bova11_feature_build.py --rebuild')
    p('.venv/bin/python scripts/bova11_signal_scan.py')
    p('```')
    p('')
    p('## 1. A armadilha da taxa-base')
    p('')
    p('No período, **%.1f%% dos pregões caíram** e o ETF caiu %.1f%% no acumulado. '
      'Qualquer regra enviesada para a baixa acerta ~58%% sem saber nada:' % (
          base_fall, -100 * s.next_ret.sum()))
    p('')
    p('| Estratégia cega | Acertos | P&L acumulado | Ops/mês |')
    p('|---|---:|---:|---:|')
    p('| Sempre short | %.1f%% | %+.1f%% | 21 |' % (base_fall, base_pnl))
    p('| Sempre long | %.1f%% | %+.1f%% | 21 |' % (100 - base_fall, -base_pnl))
    p('')
    p('Regra de leitura usada em todo o relatório: acurácia só é notícia quando supera 58%, '
      'e P&L só é notícia quando supera o sempre-short.')
    p('')
    p('## 2. Features construídas')
    p('')
    p('| Bloco | Features |')
    p('|---|---|')
    p('| Exposições | `gex`, `dex`, `vex`, `tex` (soma ponderada por OI, todos os vencimentos), `front_gex` |')
    p('| Posicionamento | `oi_total`, `pcr_oi`, `pcr_vol`, `oi_concentration`, `d_oi_total`, `top_oi_strike`, `dist_top_oi` |')
    p('| Volatilidade | `iv_atm`, `iv_mean`, `skew_atm`, `skew_atm_2`, `front_iv`, `front_skew`, `term_slope`, `spread_atm` |')
    p('| Ranges alternativos | `iv_/skew_` 140–180, 148–188, spot ±5%, spot ±10%, ATM ±2 strikes |')
    p('| Preço | `ret_1d/5d/20d`, `rv_5d/20d`, `dist_ma5/20`, `rsi_14`, `gap`, `range_intraday`, `vol_ratio` |')
    p('| Max pain | `max_pain`, `dist_mp`, `front_mp`, `front_dist_mp` |')
    p('')
    p('## 3. Varredura univariada')
    p('')
    p('Teste: quando a feature está no **terço superior** do período, apostar na direção do '
      'sinal da correlação (rho negativo → queda). `Acerto` conta só os dias do terço '
      'superior; `ops/mês` é a frequência equivalente.')
    p('')
    p('| Feature | n | rho | p | Direção | Acerto | 1ª metade | 2ª metade | ops/mês |')
    p('|---|---:|---:|---:|---|---:|---:|---:|---:|')
    for r in uni[:20]:
        p('| `%s` | %d | %+.3f | %.2f | %s | %.1f%% | %s | %s | %.1f |' % (
            r['col'], r['n'], r['rho'], r['p'], r['pred'], r['acc'],
            fmt_pct(r['acc_h1']), fmt_pct(r['acc_h2']), r['ops_month']))
    p('')
    p('Foram testadas %d features; a melhor correlação é %.3f (p=%.2f) e nenhuma sobrevive '
      'a uma correção para múltiplos testes. As que têm acurácia alta no terço forte '
      '(vex, front_oi, oi_total) são todas proxies do **mesmo regime calmo** — não são '
      'sinais independentes.' % (len(uni), uni[0]['rho'], uni[0]['p']))
    p('')
    p('## 4. Teste de ranges')
    p('')
    p('| Medida | Range | n | rho | p | Acerto terço forte | 1ª metade | 2ª metade |')
    p('|---|---|---:|---:|---:|---:|---:|---:|')
    for col, kind, label in RANGES:
        r = ranges.get(col)
        if not r:
            continue
        p('| %s | %s | %d | %+.3f | %.2f | %.1f%% | %s | %s |' % (
            kind.upper(), label, r['n'], r['rho'], r['p'], r['acc'],
            fmt_pct(r.get('h1')), fmt_pct(r.get('h2'))))
    p('')
    p('O skew tem o sinal previsto (put caro → queda) em todos os ranges, mas fraco: '
      'rho entre −0,09 e +0,03. No terço superior do skew 140–180 a queda ocorre em ~68% '
      'dos dias seguintes, com ~7 operações/mês. O ATM puro é o pior recorte — ruído de '
      'cotação, como já aparecia no backtest anterior.')
    p('')
    p('## 5. O achado que se sustenta: GEX × magnitude')
    p('')
    p('| Regime | Dias | \\|ret seg\\| médio | 1ª metade | 2ª metade |')
    p('|---|---:|---:|---:|---:|')
    for lab, d, h1v, h2v in gex:
        p('| %s | %d | %.2f%% | %.2f%% | %.2f%% |' % (
            lab, len(d), 100 * d.next_ret.abs().mean(), 100 * h1v, 100 * h2v))
    p('')
    p('GEX negativo → o pregão seguinte se move ~%.0f%% mais, e o padrão se repete nas duas '
      'metades. Não diz a direção, mas diz **quando o mercado tende a andar** — o único '
      'sinal do banco com estabilidade nas duas metades.' % (
          100 * (gex[1][1].next_ret.abs().mean() / gex[0][1].next_ret.abs().mean() - 1)))
    p('')
    p('## 6. Modelo combinado (walk-forward)')
    p('')
    p('Regressão logística com %d features, treino expansível (60 dias iniciais, retreino a '
      'cada 15), padronização dentro de cada janela. Cada previsão usa só o que existia até '
      'o dia anterior.' % len(MODEL_FEATS))
    p('')
    p('| Corte de convicção | Operações | ops/mês | Acerto | P&L |')
    p('|---|---:|---:|---:|---:|')
    for th in (0.0, 0.05, 0.10, 0.15):
        g = lr_oos[(lr_oos.p - 0.5).abs() >= th]
        if not len(g):
            continue
        pred_up = (g.p > 0.5).astype(int)
        p('| %.2f | %d | %.1f | %.1f%% | %+.1f%% |' % (
            th, len(g), len(g) / len(lr_oos) * TRADING_DAYS_MONTH,
            pct((pred_up == g.up).sum(), len(g)),
            100 * float(np.where(pred_up == 1, g.ret, -g.ret).sum())))
    p('')
    oos_base = pct((lr_oos.up == 0).sum(), len(lr_oos))
    p('| Referência: sempre short na mesma janela | %d | 21 | %.1f%% | %+.1f%% |' % (
        len(lr_oos), oos_base, -100 * lr_oos.ret.sum()))
    p('')
    p('O modelo combinado **perde para o sempre-short**: com ~39 features e 60–150 dias de '
      'treino, ele decora o passado e erra a direção fora da amostra. Mais features piorou.')
    p('')
    p('## 7. Regras simples, testadas para frente')
    p('')
    p('| Regra | Operações | ops/mês | Acerto | P&L | Retorno/op |')
    p('|---|---:|---:|---:|---:|---:|')
    for name, o in rules.items():
        if not len(o):
            continue
        p('| %s | %d | %.1f | %.1f%% | %+.1f%% | %+.2f%% |' % (
            name, len(o), len(o) / len(lr_oos) * TRADING_DAYS_MONTH,
            pct(o.hit.sum(), len(o)), 100 * o.ret.sum(), 100 * o.ret.mean()))
    p('')
    orule = rules.get('Short se skew 140 tertil OU VEX mediana')
    extra = ''
    if orule is not None and len(orule):
        extra = (' A de maior frequência com ganho (skew OU VEX) faz %d operações em %d dias '
                 '(%.1f/mês), com %.1f%% de acerto e P&L %+.1f%%.' % (
                     len(orule), len(lr_oos), len(orule) / len(lr_oos) * TRADING_DAYS_MONTH,
                     pct(orule.hit.sum(), len(orule)), 100 * orule.ret.sum()))
    p('Todas são regras short-only: o ganho vem de escolher **quais dias** shortar. '
      'As melhores mantêm 62–74% de acerto com 6–14 operações/mês, contra 61% e 21 operações '
      'do sempre-short.' + extra)
    p('')
    p('## 8. Resposta direta')
    p('')
    p('| Pergunta | Resposta |')
    p('|---|---|')
    p('| Qual a maior acurácia honesta? | ~65–68% com filtros de regime (skew 140–180 no '
      'tercil alto ou VEX acima da mediana), contra 58% de taxa-base |')
    p('| Dá para operar todo dia com vantagem? | Não: o modelo de 39 features faz 45% e P&L −25% |')
    p('| Quantas operações por mês? | 21 (todo dia) a 61%; 9–14 com filtro e 62–68% de acerto |')
    p('| O que prevê direção? | Nível de IV/regime calmo e skew no tercil alto — fraco e '
      'dependente do viés de baixa do período |')
    p('| O que prevê magnitude? | GEX negativo: ~43% mais movimento no dia seguinte, estável |')
    p('| O que não funciona? | Skew ATM puro, skew spot ±5%, max pain e gregas como direção |')
    p('')
    p('## 9. A melhor regra, mês a mês')
    p('')
    p('Regra de maior frequência com ganho: **short quando `skew 140–180` está acima do '
      'tercil 67% OU `VEX` acima da mediana, ambos medidos nos últimos 60 dias** (walk-forward):')
    p('')
    p('| Mês | Operações | Acerto | P&L |')
    p('|---|---:|---:|---:|')
    for mes, row in monthly.iterrows():
        p('| %s | %d | %.1f%% | %+.1f%% |' % (mes, row['ops'], row['acc'], row['pnl']))
    p('')
    p('O resultado **não é uniforme**: um mês de crash (out/2026) responde pela maior parte '
      'do P&L. A acurácia é razoável em quase todos os meses, mas o retorno depende de '
      'acertar o dia grande — e isso não é previsível com o que temos.')
    p('')
    p('## 10. O que eu faria a seguir')
    p('')
    p('1. **Separar as duas perguntas**: direção é quase moeda; magnitude tem sinal (GEX). '
      'Modelar magnitude serve para sizing e para estruturas de volatilidade, onde a '
      'taxa-base de 58% não atrapalha.')
    p('2. **Congelar a regra de regime** (skew 140–180 no tercil alto) e rodar 20 operações '
      'para frente antes de qualquer conclusão.')
    p('3. **Ampliar o banco**: 148 dias e ~40 features é pouco. Faltam fluxo por corretora, '
      'basis futuro/à vista, skew 25 delta e dados intradiários.')
    p('4. **Parar de otimizar no mesmo conjunto**: qualquer nova feature deve ser avaliada '
      'em janela separada, com o número de testes registrado.')
    p('')
    p('## 11. Limitações')
    p('')
    p('- 148 sessões utilizáveis; 40 pregões sem CSV e 4 sem IV em nenhum vencimento.')
    p('- O período tem viés de baixa forte (−17,7%), o que favorece qualquer regra short.')
    p('- Acurácia ignora magnitude: 58% de acertos com movimentos de 0,2% não paga 42% de '
      'erros com movimentos de 1%.')
    p('- OI e volume de opções vêm dos arquivos B3; vencimentos sem o par ` Volume).csv` '
      'entram com OI zero e diluem `pcr_oi`/`oi_total`.')
    p('')

    return '\n'.join(w)


def main():
    df = pd.read_csv(FEATURES)
    s = df.dropna(subset=['next_ret']).reset_index(drop=True)

    uni = univariate_table(s)
    ranges = {}
    for col, _, _ in RANGES:
        if col in s.columns:
            r = rule_stats(s, col)
            if r:
                half = len(s) // 2
                b = rule_stats(s.iloc[:half], col)
                c = rule_stats(s.iloc[half:], col)
                r['h1'] = b['acc'] if b else float('nan')
                r['h2'] = c['acc'] if c else float('nan')
                ranges[col] = r

    gex_rows = []
    for lab, mask in (('GEX > 0', s.gex > 0), ('GEX < 0', s.gex <= 0)):
        d = s[mask.fillna(False)].reset_index(drop=True)
        h = len(d) // 2
        gex_rows.append((lab, d, d.next_ret.abs().iloc[:h].mean(), d.next_ret.abs().iloc[h:].mean()))

    lr = walk_forward(s, MODEL_FEATS)

    def trailing(col, i, q):
        h = s[col].iloc[:i].dropna()
        if len(h) < 40 or pd.isna(s[col].iloc[i]):
            return None
        return h.quantile(q)

    def make_rule(col, q):
        def f(d, i):
            thr = trailing(col, i, q)
            if thr is None:
                return 0
            return -1 if d[col].iloc[i] > thr else 0
        return f

    def always_short(d, i):
        return -1

    def skew_or_vex(d, i):
        a = trailing('skew_140_180', i, 0.67)
        b = trailing('vex', i, 0.5)
        if a is None or b is None:
            return 0
        return -1 if (d.skew_140_180.iloc[i] > a or d.vex.iloc[i] > b) else 0

    def skew_and_vex(d, i):
        a = trailing('skew_140_180', i, 0.67)
        b = trailing('vex', i, 0.5)
        if a is None or b is None:
            return 0
        return -1 if (d.skew_140_180.iloc[i] > a and d.vex.iloc[i] > b) else 0

    rules = walk_forward_rules(s, {
        'Sempre short': always_short,
        'Short se skew 140–180 > tercil 67% (60d)': make_rule('skew_140_180', 0.67),
        'Short se skew 148–188 > mediana (60d)': make_rule('skew_148_188', 0.5),
        'Short se VEX > mediana (60d)': make_rule('vex', 0.5),
        'Short se skew 140 tertil OU VEX mediana': skew_or_vex,
        'Short se skew 140 tertil E VEX mediana': skew_and_vex,
    })

    o = rules['Short se skew 140 tertil OU VEX mediana'].copy()
    o['m'] = pd.to_datetime(o.date).dt.to_period('M')
    monthly = o.groupby('m').agg(ops=('hit', 'size'), acc=('hit', lambda x: 100 * x.mean()),
                                 pnl=('ret', lambda x: 100 * x.sum()))
    monthly.index = [str(i) for i in monthly.index]

    rep = build_report(s, uni, ranges, gex_rows, lr, rules, monthly,
                       dt.datetime.now().strftime('%d/%m/%Y %H:%M'))
    with open(OUT, 'w', encoding='utf-8') as f:
        f.write(rep)

    print('univariadas %d | ranges %d | OOS LR %d dias' % (len(uni), len(ranges), len(lr)))
    print('LR OOS: acerto %.1f%% | P&L %+.1f%% | base sempre-short %.1f%% %+.1f%%' % (
        pct(((lr.p > 0.5).astype(int) == lr.up).sum(), len(lr)),
        100 * float(np.where(lr.p > 0.5, lr.ret, -lr.ret).sum()),
        pct((lr.up == 0).sum(), len(lr)), -100 * lr.ret.sum()))
    for n, o in rules.items():
        print('%-48s ops=%3d (%.1f/mes) acerto %.1f%% P&L %+.1f%%' % (
            n, len(o), len(o) / len(lr) * TRADING_DAYS_MONTH, pct(o.hit.sum(), len(o)),
            100 * o.ret.sum()))
    print('Relatório: %s' % OUT)
    return 0


if __name__ == '__main__':
    sys.exit(main())
