#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Compara modelos lineares e não lineares na mesma validação walk-forward.

Protocolo: treino expansível a partir de 60 sessões, retreino a cada 15,
features padronizadas quando o modelo exige, previsão sempre com dados até D−1.

Requer scikit-learn (instalado no .venv para esta análise).

Uso:
  python3 scripts/bova11_nonlinear_models.py
"""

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
from sklearn.pipeline import make_pipeline  # noqa: E402
from sklearn.preprocessing import StandardScaler  # noqa: E402

FEATURES = os.path.join(_ROOT, 'history', 'bova11_features_2026.csv')
START, STEP = 60, 15
DAYS_MONTH = 21.0


def walk_forward(df, make, start=START, step=STEP):
    rows = []
    for t0 in range(start, len(df), step):
        tr, te = df.iloc[:t0], df.iloc[t0:t0 + step]
        use = [c for c in MODEL_FEATS if tr[c].notna().mean() >= 0.8]
        X = tr[use].fillna(tr[use].median()).fillna(0).values
        Xt = te[use].fillna(tr[use].median()).fillna(0).values
        m = make()
        m.fit(X, tr.next_up.values)
        p = m.predict_proba(Xt)[:, 1]
        for prob, row in zip(p, te.itertuples()):
            rows.append((row.date, prob, row.next_ret, row.next_up))
    return pd.DataFrame(rows, columns=['date', 'p', 'ret', 'up'])


def main():
    df = pd.read_csv(FEATURES).dropna(subset=['next_ret']).reset_index(drop=True)

    models = [
        ('Logística L2 (C=0,1)', lambda: make_pipeline(StandardScaler(),
                                                       LogisticRegression(C=0.1, max_iter=2000))),
        ('Logística L2 (C=1)', lambda: make_pipeline(StandardScaler(),
                                                     LogisticRegression(C=1.0, max_iter=2000))),
        ('GB stumps (depth 1)', lambda: GradientBoostingClassifier(
            n_estimators=150, max_depth=1, learning_rate=0.05, random_state=0)),
        ('GB depth 2', lambda: GradientBoostingClassifier(
            n_estimators=100, max_depth=2, learning_rate=0.05, random_state=0)),
        ('RF depth 3', lambda: RandomForestClassifier(
            n_estimators=400, max_depth=3, min_samples_leaf=5, random_state=0)),
    ]

    print('%-28s %8s %8s | %6s %8s %8s' % ('modelo', 'acerto', 'P&L', 'queda', 'acerto', 'P&L'))
    for name, make in models:
        o = walk_forward(df, make)
        pred_up = (o.p > 0.5).astype(int)
        acc = 100 * ((pred_up == 1) == (o.up == 1)).mean()
        pnl = 100 * np.where(pred_up == 1, o.ret, -o.ret).sum()
        g = o[o.p <= 0.5]
        print('%-28s %7.1f%% %+7.1f%% | %6d %7.1f%% %+7.1f%%' % (
            name, acc, pnl, len(g), 100 * (g.up == 0).mean(), -100 * g.ret.sum()))

    o = walk_forward(df, models[0][1])
    print('%-28s %7.1f%% %+7.1f%%' % ('Sempre short', 100 * (o.up == 0).mean(), -100 * o.ret.sum()))
    return 0


if __name__ == '__main__':
    sys.exit(main())
