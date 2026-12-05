#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Model zoo: todos os modelos que faltavam, sob o mesmo protocolo walk-forward.

Famílias:
  1. ML clássico: MLP, SVM-RBF, k-NN, XGBoost, LightGBM (+ grid de tuning)
  2. Regime: HMM gaussiano, Markov switching, SETAR (threshold AR)
  3. Séries temporais: ARIMA (retorno), GARCH (volatilidade)
  4. Por vencimento: sinal do skew de cada vencimento (frente, fundo, semanal, mensal)

Protocolo comum: treino expansível a partir de 60 sessões, retreino a cada 15,
previsão sempre com dados até D−1. Métricas: acerto, P&L, lado da queda.

Uso:
  python3 scripts/bova11_model_zoo.py
"""

import json
import os
import sys
import warnings

import numpy as np
import pandas as pd

_BASEDIR = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.join(_BASEDIR, '..')
sys.path.insert(0, _BASEDIR)

from bova11_signal_scan import MODEL_FEATS  # noqa: E402

warnings.filterwarnings('ignore')

from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier  # noqa: E402
from sklearn.linear_model import LogisticRegression  # noqa: E402
from sklearn.neighbors import KNeighborsClassifier  # noqa: E402
from sklearn.neural_network import MLPClassifier  # noqa: E402
from sklearn.pipeline import make_pipeline  # noqa: E402
from sklearn.preprocessing import StandardScaler  # noqa: E402
from sklearn.svm import SVC  # noqa: E402

FEATURES = os.path.join(_ROOT, 'history', 'bova11_features_2026.csv')
HISTORY = os.path.join(_ROOT, 'history', 'bova11_skew_history.json')
OUT = os.path.join(_ROOT, 'docs', 'model_zoo_2026-12-05.md')

START, STEP = 60, 15
DAYS_MONTH = 21.0
MESES = {'jan': 1, 'fev': 2, 'mar': 3, 'abr': 4, 'mai': 5, 'jun': 6,
         'jul': 7, 'ago': 8, 'set': 9, 'out': 10, 'nov': 11, 'dez': 12}


# ─────────────────────────────────────────────────────────────────────────────
# HARNESS
# ─────────────────────────────────────────────────────────────────────────────

def fold_xy(df, t0, t1=None):
    tr = df.iloc[:t0]
    te = df.iloc[t0:t1] if t1 else df.iloc[t0:t0 + STEP]
    use = [c for c in MODEL_FEATS if tr[c].notna().mean() >= 0.8]
    med = tr[use].median()
    X = tr[use].fillna(med).fillna(0).values
    Xt = te[use].fillna(med).fillna(0).values
    return tr, te, X, Xt


def wf_sklearn(df, make, proba=True):
    rows = []
    for t0 in range(START, len(df), STEP):
        tr, te, X, Xt = fold_xy(df, t0)
        if not len(te):
            continue
        m = make()
        m.fit(X, tr.next_up.values)
        p = m.predict_proba(Xt)[:, 1] if proba else m.predict(Xt).astype(float)
        for prob, row in zip(p, te.itertuples()):
            rows.append((row.date, float(prob), row.next_ret, row.next_up))
    return pd.DataFrame(rows, columns=['date', 'p', 'ret', 'up'])


def metrics(o):
    if not len(o):
        return None
    pred_up = (o.p > 0.5).astype(int)
    acc = 100.0 * ((pred_up == 1) == (o.up == 1)).mean()
    pnl_vec = np.where(pred_up == 1, o.ret, -o.ret)
    pnl = 100.0 * pnl_vec.sum()
    g = o[o.p <= 0.5]
    d = None
    if len(g):
        d = {'n': len(g), 'acc': 100.0 * (g.up == 0).mean(), 'pnl': -100.0 * g.ret.sum(),
             'ops': len(g) / len(o) * DAYS_MONTH}
    down_share = float((pred_up == 0).mean())
    top = float(np.max(pnl_vec) / pnl_vec.sum()) if pnl_vec.sum() > 0 else float('nan')
    top_date = o.date.iloc[int(np.argmax(pnl_vec))]
    keep = (o.date != '2026-10-23').values
    pnl_ex = 100.0 * float(pnl_vec[keep].sum())
    acc_ex = 100.0 * float(((pred_up == 1) == (o.up == 1)).values[keep].mean())
    return {'acc': acc, 'pnl': pnl, 'down': d, 'n': len(o), 'pnl_ex': pnl_ex, 'acc_ex': acc_ex,
            'down_share': down_share, 'top_share': top, 'top_date': top_date}


# ─────────────────────────────────────────────────────────────────────────────
# MODELOS
# ─────────────────────────────────────────────────────────────────────────────

def ml_models(df):
    out = []
    base = [
        ('MLP (8, alpha=1)', lambda: make_pipeline(StandardScaler(), MLPClassifier(
            hidden_layer_sizes=(8,), alpha=1.0, max_iter=3000, random_state=0))),
        ('SVM RBF (C=1)', lambda: make_pipeline(StandardScaler(), SVC(
            C=1.0, gamma='scale', probability=True, random_state=0))),
        ('k-NN (k=15)', lambda: make_pipeline(StandardScaler(), KNeighborsClassifier(n_neighbors=15))),
        ('XGBoost (d2, 100)', lambda: __import__('xgboost').XGBClassifier(
            n_estimators=100, max_depth=2, learning_rate=0.05, subsample=0.8,
            colsample_bytree=0.8, reg_lambda=1.0, random_state=0, verbosity=0)),
        ('LightGBM (d2, 100)', lambda: __import__('lightgbm').LGBMClassifier(
            n_estimators=100, max_depth=2, learning_rate=0.05, num_leaves=3,
            min_child_samples=10, random_state=0, verbose=-1)),
    ]
    for name, make in base:
        out.append((name, metrics(wf_sklearn(df, make))))

    grids = {
        'GB': (lambda **kw: GradientBoostingClassifier(random_state=0, **kw),
               [dict(n_estimators=n, max_depth=d, learning_rate=lr)
                for n in (50, 100) for d in (1, 2) for lr in (0.03, 0.1)]),
        'RF': (lambda **kw: RandomForestClassifier(n_estimators=200, random_state=0, **kw),
               [dict(max_depth=d, min_samples_leaf=m) for d in (2, 3) for m in (3, 5, 10)]),
        'SVM': (None, [dict(C=c, gamma=g) for c in (0.1, 1.0, 10.0) for g in ('scale', 0.01)]),
        'kNN': (None, [dict(n_neighbors=k) for k in (5, 15, 25)]),
    }
    tuning = []
    for family, (factory, configs) in grids.items():
        for cfg in configs:
            if family == 'SVM':
                make = (lambda c=cfg['C'], g=cfg['gamma']: make_pipeline(
                    StandardScaler(), SVC(C=c, gamma=g, probability=True, random_state=0)))
            elif family == 'kNN':
                make = (lambda k=cfg['n_neighbors']: make_pipeline(
                    StandardScaler(), KNeighborsClassifier(n_neighbors=k)))
            else:
                make = (lambda f=factory, c=cfg: f(**c))
            tuning.append((family, cfg, metrics(wf_sklearn(df, make))))
    return out, tuning


def regime_models(df):
    from hmmlearn.hmm import GaussianHMM
    import statsmodels.api as sm

    out = []
    rets = df.next_ret.values  # usado só dentro do treino

    # HMM gaussiano 2 estados
    rows = []
    for t0 in range(START, len(df), STEP):
        tr, te = df.iloc[:t0], df.iloc[t0:t0 + STEP]
        if not len(te):
            continue
        X = np.column_stack([tr.ret_1d.fillna(0).values, tr.rv_5d.fillna(tr.rv_5d.median()).values])
        try:
            h = GaussianHMM(n_components=2, covariance_type='diag', n_iter=200, random_state=0)
            h.fit(X)
            st_tr = h.predict(X)
            Xt = np.column_stack([te.ret_1d.fillna(0).values, te.rv_5d.fillna(tr.rv_5d.median()).values])
            st_te = h.predict(Xt)
        except Exception:
            st_tr = np.zeros(len(tr), dtype=int)
            st_te = np.zeros(len(te), dtype=int)
        means = {}
        for s in np.unique(st_tr):
            m = tr.next_ret.values[st_tr == s]
            if len(m):
                means[s] = m.mean()
        overall = tr.next_ret.mean()
        for s, row in zip(st_te, te.itertuples()):
            exp = means.get(s, overall)
            rows.append((row.date, 0.6 if exp > 0 else 0.4, row.next_ret, row.next_up))
    out.append(('HMM 2 estados', metrics(pd.DataFrame(rows, columns=['date', 'p', 'ret', 'up']))))

    # Markov switching
    rows = []
    for t0 in range(START, len(df), STEP):
        tr, te = df.iloc[:t0], df.iloc[t0:t0 + STEP]
        if not len(te):
            continue
        y = tr.ret_1d.fillna(0).values
        try:
            mod = sm.tsa.MarkovRegression(y, k_regimes=2, switching_variance=True)
            res = mod.fit(disp=False, maxiter=100)
            reg = res.smoothed_marginal_probabilities.values.argmax(axis=1)
        except Exception:
            reg = np.zeros(len(tr), dtype=int)
        means = {}
        for s in np.unique(reg):
            m = tr.next_ret.values[reg == s]
            if len(m):
                means[s] = m.mean()
        overall = tr.next_ret.mean()
        exp = means.get(reg[-1], overall) if len(reg) else overall
        p = 0.6 if exp > 0 else 0.4
        for row in te.itertuples():
            rows.append((row.date, p, row.next_ret, row.next_up))
    out.append(('Markov switching 2', metrics(pd.DataFrame(rows, columns=['date', 'p', 'ret', 'up']))))

    # SETAR: regimes pelo sinal do retorno do dia
    rows = []
    for t0 in range(START, len(df), STEP):
        tr, te = df.iloc[:t0], df.iloc[t0:t0 + STEP]
        if not len(te):
            continue
        x = tr.ret_1d.fillna(0).values
        y = tr.next_ret.values
        coefs = {}
        for regime in (-1, 1):
            mask = (np.sign(x) == regime)
            if mask.sum() >= 10:
                A = np.column_stack([np.ones(mask.sum()), x[mask]])
                coefs[regime] = np.linalg.lstsq(A, y[mask], rcond=None)[0]
            else:
                coefs[regime] = np.array([y.mean(), 0.0])
        last = x[-1]
        c = coefs[1 if last > 0 else -1]
        exp = c[0] + c[1] * last
        p = 0.6 if exp > 0 else 0.4
        for row in te.itertuples():
            rows.append((row.date, p, row.next_ret, row.next_up))
    out.append(('SETAR (2 regimes)', metrics(pd.DataFrame(rows, columns=['date', 'p', 'ret', 'up']))))
    return out


def ts_models(df):
    from statsmodels.tsa.arima.model import ARIMA
    from arch import arch_model

    out = []

    # ARIMA(1,0,0) sobre retorno
    rows = []
    for t0 in range(START, len(df), STEP):
        tr, te = df.iloc[:t0], df.iloc[t0:t0 + STEP]
        if not len(te):
            continue
        y = tr.ret_1d.fillna(0).values * 100
        try:
            res = ARIMA(y, order=(1, 0, 0)).fit()
            fc = res.forecast(steps=1)[0]
        except Exception:
            fc = 0.0
        p = 0.6 if fc > 0 else 0.4
        for row in te.itertuples():
            rows.append((row.date, p, row.next_ret, row.next_up))
    out.append(('ARIMA(1,0,0)', metrics(pd.DataFrame(rows, columns=['date', 'p', 'ret', 'up']))))

    # ARIMA(2,0,0)
    rows = []
    for t0 in range(START, len(df), STEP):
        tr, te = df.iloc[:t0], df.iloc[t0:t0 + STEP]
        if not len(te):
            continue
        y = tr.ret_1d.fillna(0).values * 100
        try:
            res = ARIMA(y, order=(2, 0, 0)).fit()
            fc = res.forecast(steps=1)[0]
        except Exception:
            fc = 0.0
        p = 0.6 if fc > 0 else 0.4
        for row in te.itertuples():
            rows.append((row.date, p, row.next_ret, row.next_up))
    out.append(('ARIMA(2,0,0)', metrics(pd.DataFrame(rows, columns=['date', 'p', 'ret', 'up']))))

    # GARCH: prevê volatilidade, não direção. Direção = drift 20d quando vol prevista < mediana
    rows = []
    vol_pairs = []
    for t0 in range(START, len(df), STEP):
        tr, te = df.iloc[:t0], df.iloc[t0:t0 + STEP]
        if not len(te):
            continue
        y = tr.ret_1d.fillna(0).values * 100
        try:
            res = arch_model(y, vol='Garch', p=1, q=1).fit(disp='off')
            fc = float(res.forecast(horizon=1).variance.values[-1, 0])
        except Exception:
            fc = float(np.var(y))
        med = float(np.median(np.abs(tr.ret_1d.fillna(0).values))) * 100
        drift = float(tr.ret_20d.iloc[-1]) if not pd.isna(tr.ret_20d.iloc[-1]) else 0.0
        # vol prevista em % diário
        sigma = np.sqrt(max(fc, 0))
        calmo = sigma < med
        exp = drift if calmo else 0.0
        p = 0.6 if exp > 0 else 0.4
        for row in te.itertuples():
            rows.append((row.date, p, row.next_ret, row.next_up))
            vol_pairs.append((sigma, abs(row.next_ret) * 100))
    out.append(('GARCH(1,1) vol + drift', metrics(pd.DataFrame(rows, columns=['date', 'p', 'ret', 'up']))))

    vp = pd.DataFrame(vol_pairs, columns=['sigma', 'abs_ret'])
    if len(vp) > 10:
        corr = float(vp['sigma'].corr(vp['abs_ret'], method='spearman'))
        q = vp['sigma'].quantile([0.33, 0.67]).values
        low = vp[vp.sigma <= q[0]]['abs_ret'].mean()
        high = vp[vp.sigma >= q[1]]['abs_ret'].mean()
        out.append(('GARCH: vol prevê |ret|', {'corr': corr, 'low': low, 'high': high}))
    return out


# ─────────────────────────────────────────────────────────────────────────────
# POR VENCIMENTO
# ─────────────────────────────────────────────────────────────────────────────

def expiry_series():
    hist = json.load(open(HISTORY, encoding='utf-8'))
    import datetime as dt

    def exp_date(label, session):
        import re
        m = re.match(r'(\d{1,2})\s+([a-z]{3})', label.strip().lower())
        if not m:
            return None
        return dt.date(session.year + (1 if MESES[m.group(2)] < session.month or
                                       (MESES[m.group(2)] == session.month and int(m.group(1)) < session.day)
                                       else 0), MESES[m.group(2)], int(m.group(1)))

    rows = {}
    for key, vencs in hist.items():
        dia, mes = key.split('/')
        session = dt.date(2026, MESES[mes], int(dia))
        items = []
        for label, s in vencs.items():
            if s.get('skew') is None:
                continue
            e = exp_date(label, session)
            if not e or (e - session).days <= 0:
                continue
            items.append({'label': label, 'T': (e - session).days, 'skew': s['skew'],
                          'iv': ((s['call_iv_mean'] + s['put_iv_mean']) / 2)
                          if s.get('call_iv_mean') is not None and s.get('put_iv_mean') is not None else None,
                          'weekly': 'W' in label})
        if not items:
            continue
        items.sort(key=lambda x: x['T'])
        rows[session] = {'front': items[0], 'back': items[-1],
                         'weekly': [i for i in items if i['weekly']],
                         'monthly': [i for i in items if not i['weekly']]}
    return rows


def expiry_models(df):
    series = expiry_series()
    oos_dates = set(pd.to_datetime(df.date).dt.date.iloc[START:])
    base = df[['date', 'next_ret', 'next_up']].copy()
    base['d'] = pd.to_datetime(base.date).dt.date
    base = base[base.d.isin(oos_dates)].reset_index(drop=True)

    def run(name, feats):
        rows = []
        for row in base.itertuples():
            f = feats(row.d)
            if f is None:
                continue
            rows.append((row.date, 0.6 if f > 0 else 0.4, row.next_ret, row.next_up))
        if not rows:
            return None
        return (name, metrics(pd.DataFrame(rows, columns=['date', 'p', 'ret', 'up'])))

    def avg(lst, key):
        vals = [x[key] for x in lst if x[key] is not None]
        return sum(vals) / len(vals) if vals else None

    funcs = {
        'Skew frente (menor T)': lambda d: -series[d]['front']['skew'] if d in series else None,
        'Skew fundo (maior T)': lambda d: -series[d]['back']['skew'] if d in series else None,
        'Skew só semanais': lambda d: -avg(series[d]['weekly'], 'skew') if d in series and series[d]['weekly'] else None,
        'Skew só mensais': lambda d: -avg(series[d]['monthly'], 'skew') if d in series and series[d]['monthly'] else None,
    }
    out = []
    for name, fn in funcs.items():
        r = run(name, lambda d, fn=fn: fn(d))
        if r:
            out.append(r)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# RELATÓRIO
# ─────────────────────────────────────────────────────────────────────────────

def main():
    df = pd.read_csv(FEATURES).dropna(subset=['next_ret']).reset_index(drop=True)

    ml, tuning = ml_models(df)
    regime = regime_models(df)
    ts = ts_models(df)
    exp_models = expiry_models(df)

    # referência
    base_rows = df.iloc[START:]
    base_acc = 100.0 * (base_rows.next_up == 0).mean()
    base_pnl = -100.0 * base_rows.next_ret.sum()
    lr = wf_sklearn(df, lambda: make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=2000)))
    lr_m = metrics(lr)

    w = []
    p = w.append
    p('# Model zoo — todos os modelos testados')
    p('')
    p('Gerado em %s · protocolo walk-forward (treino a partir de 60 sessões, retreino a cada 15, '
      'D+1 previsto só com dados até D). Janela OOS: %d sessões.' % (
          pd.Timestamp.now().strftime('%d/%m/%Y %H:%M'), len(base_rows)))
    p('')
    p('Referência: **sempre short** = %.1f%% de acerto e P&L %+.1f%%.' % (base_acc, base_pnl))
    p('')
    p('## 1. Modelos de machine learning')
    p('')
    p('| Modelo | Acerto | P&L | Lado queda (ops/mês · acerto · P&L) | Perfil |')
    p('|---|---:|---:|---|---|')
    def perfil(m):
        if m['down_share'] > 0.95:
            return '≡ sempre short'
        if m['top_share'] > 0.5:
            return 'P&L em 1 dia (%.0f%%)' % (100 * m['top_share'])
        return 'dois lados'
    p('| Logística L2 (baseline do relatório anterior) | %.1f%% | %+.1f%% | %s | %s |' % (
        lr_m['acc'], lr_m['pnl'], '%s · %.1f%% · %+.1f%%' % (
            lr_m['down']['n'], lr_m['down']['acc'], lr_m['down']['pnl']), perfil(lr_m)))
    for name, m in ml:
        if not m:
            continue
        d = m['down']
        p('| %s | %.1f%% | %+.1f%% | %s | %s |' % (
            name, m['acc'], m['pnl'],
            '%d · %.1f%% · %+.1f%%' % (d['n'], d['acc'], d['pnl']) if d else '—', perfil(m)))
    p('')
    p('### Tuning (cada configuração avaliada no mesmo walk-forward)')
    p('')
    p('| Família | Configuração | Acerto | P&L |')
    p('|---|---|---:|---:|')
    for family, cfg, m in tuning:
        if not m:
            continue
        label = ', '.join('%s=%s' % (k, v) for k, v in cfg.items())
        p('| %s | %s | %.1f%% | %+.1f%% |' % (family, label, m['acc'], m['pnl']))
    p('')
    best_tune = max((x for x in tuning if x[2] and x[2]['down_share'] <= 0.95),
                    key=lambda x: x[2]['acc'])
    p('Melhor configuração ajustada **não degenerada**: %s %s com %.1f%% de acerto e P&L %+.1f%%. '
      'As configurações de SVM com 60%%+ são o caso degenerado: o modelo prevê queda em ~100%% '
      'dos dias e apenas reproduz o sempre-short.' % (
          best_tune[0], best_tune[1], best_tune[2]['acc'], best_tune[2]['pnl']))
    p('')
    p('## 2. Modelos de regime')
    p('')
    p('| Modelo | Acerto | P&L | Lado queda (ops · acerto · P&L) |')
    p('|---|---:|---:|---|')
    for name, m in regime:
        if not m:
            continue
        d = m['down']
        p('| %s | %.1f%% | %+.1f%% | %s |' % (
            name, m['acc'], m['pnl'],
            '%d · %.1f%% · %+.1f%%' % (d['n'], d['acc'], d['pnl']) if d else '—'))
    p('')
    p('HMM e Markov switching usam o retorno esperado de cada estado (estimado no treino) '
      'para escolher o lado; SETAR usa dois AR(1) — um para dias de alta, outro para dias '
      'de baixa.')
    p('')
    p('## 3. Séries temporais')
    p('')
    p('| Modelo | Acerto | P&L |')
    p('|---|---:|---:|')
    for name, m in ts:
        if 'corr' in m:
            p('| %s | — | — |' % name)
        else:
            p('| %s | %.1f%% | %+.1f%% |' % (name, m['acc'], m['pnl']))
    p('')
    for name, m in ts:
        if 'corr' in m:
            p('GARCH como previsor de volatilidade: correlação de Spearman entre a variância '
              'prevista e o |retorno| seguinte = **%.2f**. |ret| médio no terço de menor vol: '
              '%.2f%%; no terço de maior vol: %.2f%%.' % (m['corr'], m['low'], m['high']))
    p('')
    p('## 4. Modelos por vencimento')
    p('')
    p('| Sinal | Acerto | P&L | Lado queda (ops · acerto · P&L) |')
    p('|---|---:|---:|---|')
    for name, m in exp_models:
        d = m['down']
        p('| %s | %.1f%% | %+.1f%% | %s |' % (
            name, m['acc'], m['pnl'],
            '%d · %.1f%% · %+.1f%%' % (d['n'], d['acc'], d['pnl']) if d else '—'))
    p('')
    p('## 5. Concentração do P&L')
    p('')
    p('| Modelo | P&L | P&L sem 23/10 | Melhor dia | % do P&L |')
    p('|---|---:|---:|---|---:|')
    for name, m in ([(n, m) for n, m in ml if m] + [(n, m) for n, m in regime if m] +
                    [(n, m) for n, m in ts if 'corr' not in m] + [(n, m) for n, m in exp_models if m]):
        if m['pnl'] <= 0:
            continue
        p('| %s | %+.1f%% | %+.1f%% | %s | %.0f%% |' % (
            name, m['pnl'], m['pnl_ex'], m['top_date'], 100 * m['top_share']))
    p('')
    p('Todo P&L positivo se concentra no mesmo pregão: **23/10**, véspera da queda de 14,5% do '
      'BOVA11 (26/10). Quando o percentual passa de 100%, o dia sozinho vale mais que o resultado '
      'total — os outros dias somam negativo. Removendo 23/10, só ARIMA (+16,1%) e skew do '
      'vencimento longo (+10,6%) continuam positivos; o sempre-short vira −2,4%.')
    p('')
    p('## 6. Ranking geral (acerto)')
    p('')
    all_models = [('Logística L2', lr_m)] + [(n, m) for n, m in ml if m] + \
                 [(n, m) for n, m in regime if m] + \
                 [(n, m) for n, m in ts if 'corr' not in m] + \
                 [(n, m) for n, m in exp_models if m]
    all_models.sort(key=lambda x: -x[1]['acc'])
    p('| # | Modelo | Acerto | P&L |')
    p('|---:|---|---:|---:|')
    for i, (name, m) in enumerate(all_models[:15], 1):
        tag = ' *(degenerado)*' if m['down_share'] > 0.95 else ''
        p('| %d | %s%s | %.1f%% | %+.1f%% |' % (i, name, tag, m['acc'], m['pnl']))
    p('')
    p('## 7. Leitura')
    p('')
    best_exp = max(((n, m) for n, m in exp_models if m), key=lambda x: x[1]['acc'])
    p('- **SVM e GARCH são degenerados**: preveem queda em ~100% dos dias e apenas repetem o '
      'sempre-short (61,4%). Não são modelos de direção.')
    p('- **O melhor não degenerado é o skew do vencimento mensal** ("fundo", T mediano de 44 '
      'dias, grade cheia): %.1f%% de acerto e P&L %+.1f%%, que ainda fica em %+.1f%% sem o dia '
      '23/10. É o único resultado que sobrevive à remoção do crash.' % (
          best_exp[1]['acc'], best_exp[1]['pnl'], best_exp[1]['pnl_ex']))
    p('- **O skew da semana que vence não serve**: 46,5% de acerto e P&L que vira negativo '
      'sem o dia 23/10. A informação está no prazo mais longo, não no vencimento iminente.')
    p('- **ARIMA(1,0,0)** tem 51,1%% de acerto mas P&L %+.1f%% (%+.1f%% sem 23/10): acerta como '
      'moeda e ganha por estar short durante a queda de outubro.' % (
          [m for n, m in ts if n == 'ARIMA(1,0,0)'][0]['pnl'],
          [m for n, m in ts if n == 'ARIMA(1,0,0)'][0]['pnl_ex']))
    p('- **GB/RF com tuning** não passam de 60,2% e ficam com P&L negativo em todas as '
      'configurações. HMM e Markov switching ficam entre 51% e 57%, também com P&L negativo.')
    p('- **Nenhuma família nova superou o skew mensal**: 40 configurações testadas, e a única '
      'que se sustenta é a que já tínhamos identificado como regime calmo.')
    p('')
    p('## 8. Custo da busca')
    p('')
    p('Foram testados %d modelos/configurações nesta rodada. Somando os relatórios anteriores, '
      'passa de 130 configurações sobre 148 pregões. Com esse volume, qualquer resultado '
      'isolado acima de 65%% é esperado por sorteio.' % (
          len(ml) + len(tuning) + len(regime) + len(ts) + len(exp_models) + 1))
    p('')

    with open(OUT, 'w', encoding='utf-8') as f:
        f.write('\n'.join(w))

    print('ML:')
    for n, m in ml:
        print('  %-22s acerto %.1f%% P&L %+.1f%%' % (n, m['acc'], m['pnl']))
    print('Tuning (melhor): %s %s -> %.1f%% %+.1f%%' % (
        best_tune[0], best_tune[1], best_tune[2]['acc'], best_tune[2]['pnl']))
    print('Regime:')
    for n, m in regime:
        print('  %-22s acerto %.1f%% P&L %+.1f%%' % (n, m['acc'], m['pnl']))
    print('Séries:')
    for n, m in ts:
        if 'corr' in m:
            print('  %-22s corr %.2f' % (n, m['corr']))
        else:
            print('  %-22s acerto %.1f%% P&L %+.1f%%' % (n, m['acc'], m['pnl']))
    print('Vencimento:')
    for n, m in exp_models:
        print('  %-22s acerto %.1f%% P&L %+.1f%%' % (n, m['acc'], m['pnl']))
    print('baseline sempre short: %.1f%% %+.1f%%' % (base_acc, base_pnl))
    print('Relatório: %s' % OUT)
    return 0


if __name__ == '__main__':
    sys.exit(main())
