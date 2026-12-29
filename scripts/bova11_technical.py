"""OHLCV do ETF e indicadores calculados separadamente em cada horizonte."""
from datetime import date, timedelta
import json
from pathlib import Path

import numpy as np
import pandas as pd

FIELDS = ["Open", "High", "Low", "Close", "Volume"]
PERIODS = (8, 21, 50, 100, 200)


def candles(frame, ref_date):
    bars = frame[FIELDS].copy()
    bars.index = pd.DatetimeIndex(bars.index).tz_localize(None).normalize()
    bars = bars.loc[bars.index <= pd.Timestamp(ref_date)].sort_index()
    if bars.index.has_duplicates:
        raise ValueError("Datas duplicadas na série do ETF")
    valid = (np.isfinite(bars) & (bars > 0)).all(axis=1)
    valid &= bars.Low <= bars[["Open", "Close"]].min(axis=1)
    valid &= bars.High >= bars[["Open", "Close"]].max(axis=1)
    daily = bars.loc[valid]
    if daily.empty or daily.index[-1] != pd.Timestamp(ref_date):
        raise ValueError("Fechamento de referência indisponível")

    def aggregate(freq):
        # A data do candle é a última sessão observada, inclusive em períodos parciais.
        grouped = daily.assign(day=daily.index).groupby(daily.index.to_period(freq))
        return grouped.agg(dict(Open="first", High="max", Low="min", Close="last",
                                Volume="sum", day="last")).set_index("day")

    return [daily, aggregate("W-FRI"), aggregate("M")], int((~valid).sum())


def smooth(series, period, wilder=False):
    """Média recursiva com semente na média simples inicial."""
    values = series.dropna().astype(float)
    if len(values) < period:
        return pd.Series(np.nan, index=series.index)
    values.iloc[period - 1] = values.iloc[:period].mean()
    alpha = 1 / period if wilder else 2 / (period + 1)
    return values.iloc[period - 1:].ewm(alpha=alpha, adjust=False).mean().reindex(series.index)


def indicators(bars):
    out = bars.copy()
    close = bars.Close
    for n in PERIODS:
        out[f"ema{n}"] = smooth(close, n)
    out["macd"] = smooth(close, 12) - smooth(close, 26)
    out["signal"] = smooth(out.macd, 9)
    out["hist"] = out.macd - out.signal
    change = close.diff()
    gain = smooth(change.clip(lower=0), 14, True)
    loss = smooth(-change.clip(upper=0), 14, True)
    out["rsi"] = (100 * gain / (gain + loss)).mask(gain + loss == 0, 50)
    previous = close.shift()
    tr = pd.concat([bars.High - bars.Low, (bars.High - previous).abs(),
                    (bars.Low - previous).abs()], axis=1).max(axis=1)
    out["bb"] = close.rolling(20).mean()
    out["kc"] = smooth(close, 20)
    for name, width in (("bb", 2 * close.rolling(20).std(ddof=0)),
                        ("kc", 1.5 * smooth(tr, 20, True))):
        out[name + "Lo"] = out[name] - width
        out[name + "Hi"] = out[name] + width
    return out


def render_chart(frame, ref_date, spot):
    series, excluded = candles(frame, ref_date)
    if round(series[0].Close.iloc[-1], 2) != round(spot, 2):
        raise ValueError("Fechamento do ETF divergente do spot")
    payload = []
    for bars in series:
        result = indicators(bars).tail(180)
        result["date"] = result.index.strftime("%Y-%m-%d")
        payload.append(json.loads(result.to_json(orient="records", double_precision=6)))
    template = Path(__file__).with_name("assets") / "technical.html"
    return (template.read_text(encoding="utf-8")
            .replace("__SERIES__", json.dumps(payload, allow_nan=False, separators=(",", ":")))
            .replace("__EXCLUDED__", str(excluded)))


def daily_chart(ref_date, spot):
    try:
        import yfinance as yf
        frame = yf.Ticker("BOVA11.SA").history(
            start="2008-01-01", end=date.fromisoformat(ref_date) + timedelta(days=1),
            auto_adjust=False, timeout=60, repair=True, raise_errors=True)
        return render_chart(frame, ref_date, spot)
    except Exception as exc:
        print(f"  ⚠️ Análise técnica indisponível: {exc}")
        return '<p class="page-desc">Gráfico indisponível. Confira o histórico e o fechamento do ETF.</p>'
