import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from bova11_technical import candles, daily_chart, indicators, render_chart


class TechnicalTests(unittest.TestCase):
    def setUp(self):
        close = np.arange(1., 241.)
        self.frame = pd.DataFrame(dict(Open=close, Low=close-.5, High=close+.5,
                                       Close=close, Volume=100), index=pd.bdate_range("2026-01-05", periods=240))

    def test_cutoff_and_partial_candles(self):
        (day, week, month), count = candles(self.frame, "2026-02-03")
        self.assertEqual(count, 0)
        self.assertEqual(week.iloc[-1].tolist(), [21, 22.5, 20.5, 22, 200])
        self.assertEqual(month.iloc[-1].tolist(), week.iloc[-1].tolist())
        self.assertEqual(day.iloc[-1].Close, 22)
        self.assertEqual(month.index[-1], pd.Timestamp("2026-02-03"))

    def test_corrupt_bars_and_missing_reference(self):
        self.frame.iloc[0, 0] = 0
        self.frame.iloc[1, 4] = 0
        (daily, _, _), count = candles(self.frame, "2026-01-07")
        self.assertEqual((count, len(daily)), (2, 1))
        with self.assertRaises(ValueError):
            candles(self.frame, "2026-01-06")
        with self.assertRaises(ValueError):
            render_chart(self.frame, "2026-01-07", 45)

    def test_indicators_linear_prices(self):
        out = indicators(self.frame)
        self.assertTrue(pd.isna(out.ema200.iloc[198]))
        self.assertAlmostEqual(out.ema200.iloc[199], 100.5)
        self.assertAlmostEqual(out.rsi.iloc[-1], 100)
        self.assertAlmostEqual(out.macd.iloc[-1], 7)
        self.assertAlmostEqual(out["hist"].iloc[-1], 0)
        self.assertAlmostEqual(out.bbHi.iloc[19], 10.5 + 2*np.std(np.arange(1, 21)))
        self.assertAlmostEqual(out.kcLo.iloc[19], 10.5 - 1.5*(1 + 19*1.5)/20)

    def test_flat_and_short_series(self):
        self.frame.loc[:, ["Open", "Low", "High", "Close"]] = 10.
        self.assertAlmostEqual(indicators(self.frame).rsi.iloc[-1], 50)
        html = render_chart(self.frame, "2026-01-07", 10)
        self.assertIn('"ema200":null', html)
        self.assertNotIn("NaN", html)
        self.assertNotIn("2026-01-08", html)

    def test_daily_chart_requests_repair_for_partial_yahoo_bar(self):
        close = np.arange(1., 241.)
        base = pd.DataFrame(dict(Open=close, Low=close-.5, High=close+.5,
                                 Close=close, Volume=100), index=pd.bdate_range("2026-01-05", periods=240))
        faulty = base.copy()
        faulty.iloc[-1, :4] = 0.0  # barra parcial do Yahoo com OHLC zerado e fechamento válido
        faulty.iloc[-1, 3] = 240.0
        seen = {}

        def history(**kwargs):
            seen.update(kwargs)
            if kwargs.get("repair"):
                return base
            return faulty

        fake = mock.Mock()
        fake.Ticker.return_value.history.side_effect = history
        with mock.patch.dict(sys.modules, {"yfinance": fake}):
            html = daily_chart(base.index[-1].strftime("%Y-%m-%d"), 240)
        self.assertTrue(seen.get("repair"))
        self.assertGreaterEqual(seen.get("timeout", 0), 60)
        self.assertNotIn("Gráfico indisponível", html)
        self.assertIn('"Close":240', html)
