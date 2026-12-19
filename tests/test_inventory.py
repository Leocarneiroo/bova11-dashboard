import math
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))

import bova11_inventory as inventory


def synthetic_rows():
    return [
        {'strike': 90.0, 'c_oi': 10000, 'p_oi': 0, 'c_iv': 22, 'p_iv': None,
         'c_delta': 0.65, 'p_delta': -0.35, 'c_bid': 12.0, 'c_ask': 12.2,
         'p_bid': 0.1, 'p_ask': 0.2, 'c_last': 12.1, 'p_last': 0.15,
         'c_volume': 1200, 'p_volume': 30},
        {'strike': 110.0, 'c_oi': 0, 'p_oi': 10000, 'c_iv': None, 'p_iv': 22,
         'c_delta': 0.35, 'p_delta': -0.65, 'c_bid': 0.1, 'c_ask': 0.2,
         'p_bid': 12.0, 'p_ask': 12.2, 'c_last': 0.15, 'p_last': 12.1,
         'c_volume': 40, 'p_volume': 1300},
    ]


class InventoryPortfolioTests(unittest.TestCase):
    def test_historical_reference_documents_own_conventions_per_indicator(self):
        reference = inventory.historical_reference()
        for key in ('gex', 'dex_retail', 'vex', 'vega', 'tex', 'cex'):
            self.assertIn(key, reference)
            for field in ('weights', 'unit', 'formula', 'origin'):
                self.assertTrue(reference[key][field])
        self.assertEqual(reference['gex']['weights'], {'call': 1.0, 'put': -1.0})
        self.assertIn('não posição observada', reference['gex']['origin'])

    def test_coherent_portfolios_cover_inversion_both_sold_and_20pct_reductions(self):
        portfolios = inventory.portfolios()
        self.assertEqual(portfolios['reference']['weights'], {'call': 1.0, 'put': -1.0})
        self.assertEqual(portfolios['inverted']['weights'], {'call': -1.0, 'put': 1.0})
        self.assertEqual(portfolios['both_sold']['weights'], {'call': -1.0, 'put': -1.0})
        self.assertEqual(portfolios['call_reduced_20']['weights'], {'call': 0.8, 'put': -1.0})
        self.assertEqual(portfolios['put_reduced_20']['weights'], {'call': 1.0, 'put': -0.8})
        self.assertEqual(portfolios['both_reduced_20']['weights'], {'call': 0.8, 'put': -0.8})

    def test_same_inventory_applies_to_every_greek_and_inversion_flips_all_signs(self):
        row = {
            'spot': 100.0, 'gex_call': 200.0, 'gex_put': -50.0,
            'dex_retail_call': 400.0, 'dex_retail_put': -100.0,
            'vex_call': 20.0, 'vex_put': -10.0,
            'vega_call': 300.0, 'vega_put': 150.0,
            'tex_call': -40.0, 'tex_put': -20.0,
            'cex_call': 7.0, 'cex_put': -3.0,
        }
        reference = inventory.apply_inventory_to_row(row, 'reference')
        # A referência reproduz o GEX legado (put já negativo na convenção call+/put−).
        self.assertAlmostEqual(reference['gex_call'], 200.0)
        self.assertAlmostEqual(reference['gex_put'], -50.0)
        self.assertAlmostEqual(reference['gex_net'], 150.0)
        # Mesmo peso call +1 / put −1 em todas as gregas.
        self.assertAlmostEqual(reference['dex_net'], 400.0 - (-100.0))
        self.assertAlmostEqual(reference['vega_net'], 1.5)
        self.assertAlmostEqual(reference['vanna_net'], 0.30)
        self.assertAlmostEqual(reference['tex_net'], 20)
        inverted = inventory.apply_inventory_to_row(row, 'inverted')
        for metric in inventory.METRIC_PREFIXES:
            self.assertAlmostEqual(inverted[f'{metric}_call'], -reference[f'{metric}_call'])
            self.assertAlmostEqual(inverted[f'{metric}_put'], -reference[f'{metric}_put'])
            self.assertAlmostEqual(inverted[f'{metric}_net'], -reference[f'{metric}_net'])
        reduced = inventory.apply_inventory_to_row(row, 'both_reduced_20')
        self.assertAlmostEqual(reduced['gex_call'], 0.8 * reference['gex_call'])
        self.assertAlmostEqual(reduced['gex_put'], 0.8 * reference['gex_put'])
        self.assertAlmostEqual(reduced['vega_call'], 0.8 * reference['vega_call'])
        self.assertAlmostEqual(reduced['cex_put'], 0.8 * reference['cex_put'])

    def test_zero_weight_is_deterministic_zero_not_missing(self):
        row = {'spot': 100.0, 'gex_call': 200.0, 'gex_put': -50.0}
        result = inventory.apply_inventory_to_row(row, {'call': 0.0, 'put': 0.0})
        self.assertEqual(result['gex_call'], 0.0)
        self.assertEqual(result['gex_put'], 0.0)
        self.assertEqual(result['gex_net'], 0.0)
        self.assertEqual(result['gex_gross'], 0.0)


class InventoryProfileTests(unittest.TestCase):
    def test_bundle_roots_and_global_inversion_preserve_roots_and_flip_sign(self):
        rows = synthetic_rows()
        grid = [85.0 + i for i in range(31)]
        reference = inventory.build_inventory_bundle(
            {'18 dez Mensal': rows}, '16dez', 100.0, grid,
            weights='reference', session_iso='2026-12-16', rate=0.10,
        )
        inverted = inventory.build_inventory_bundle(
            {'18 dez Mensal': rows}, '16dez', 100.0, grid,
            weights='inverted', session_iso='2026-12-16', rate=0.10,
        )
        self.assertTrue(reference['flips'])
        self.assertEqual(len(reference['flips']), len(inverted['flips']))
        for left, right in zip(reference['flips'], inverted['flips']):
            self.assertAlmostEqual(left, right, places=10)
        for a, b in zip(reference['aggregate'], inverted['aggregate']):
            self.assertAlmostEqual(a['gex_net'], -b['gex_net'], places=8)

    def test_zero_portfolio_has_no_roots_and_zero_net(self):
        rows = synthetic_rows()
        grid = [85.0 + i for i in range(31)]
        zero = inventory.build_inventory_bundle(
            {'18 dez Mensal': rows}, '16dez', 100.0, grid,
            weights={'call': 0.0, 'put': 0.0}, session_iso='2026-12-16', rate=0.10,
        )
        self.assertEqual(zero['flips'], [])
        self.assertIsNone(zero['flip'])
        self.assertTrue(all(row['gex_net'] == 0.0 for row in zero['aggregate']))
        self.assertEqual(zero['regime'], 'Neutro')


class FlowScenarioTests(unittest.TestCase):
    def _current_prior(self):
        current = synthetic_rows()
        prior = []
        for row in current:
            old = dict(row)
            old['c_oi'] = row['c_oi'] * 0.9
            old['p_oi'] = row['p_oi'] * 0.9
            old['c_iv'] = 21.5 if row['c_iv'] is not None else None
            old['p_iv'] = 21.5 if row['p_iv'] is not None else None
            old['c_volume'] = row['c_volume'] * 0.8
            old['p_volume'] = row['p_volume'] * 0.8
            old['c_last'] = row['c_last'] * 0.95
            old['p_last'] = row['p_last'] * 0.95
            prior.append(old)
        return current, prior

    def test_flow_requires_previous_evidence_and_forward(self):
        current, prior = self._current_prior()
        unavailable = inventory.build_flow_scenario(current, [], forward=100.0)
        self.assertFalse(unavailable['available'])
        self.assertIn('Sem dados anteriores', unavailable['reason'])
        no_forward = inventory.build_flow_scenario(current, prior, forward=None)
        self.assertFalse(no_forward['available'])
        self.assertIn('Forward ausente', no_forward['reason'])

    def test_flow_documents_coefficients_signals_and_bounds_weights(self):
        current, prior = self._current_prior()
        scenario = inventory.build_flow_scenario(current, prior, forward=100.0)
        self.assertTrue(scenario['available'])
        self.assertEqual(set(scenario['coefficients']), set(inventory.FLOW_COEFFICIENTS))
        self.assertIn('limitation', scenario)
        self.assertIn('não identificam participante', scenario['limitation'])
        for side in ('call', 'put'):
            for strike, weight in scenario['weights'][side].items():
                if weight is not None:
                    self.assertGreaterEqual(weight, -1.0)
                    self.assertLessEqual(weight, 1.0)
        for leg in scenario['legs']:
            if leg['weight'] is not None:
                self.assertIn('distance_to_forward_pct', leg)
                self.assertIn('signals', leg)


class InventorySimulationTests(unittest.TestCase):
    @staticmethod
    def _rows():
        return synthetic_rows()

    def test_simulation_is_deterministic_and_reports_percentiles_and_roots(self):
        rows = {'18 dez Mensal': self._rows()}
        kwargs = dict(session_iso='2026-12-16', rate=0.10, n_sims=160, seed=123,
                      spot_grid=[85.0 + i for i in range(31)])
        first = inventory.simulate_inventory_uncertainty(rows, '16dez', 100.0, **kwargs)
        second = inventory.simulate_inventory_uncertainty(rows, '16dez', 100.0, **kwargs)
        self.assertTrue(first['available'])
        self.assertEqual(first['seed'], 123)
        self.assertEqual(first['n_simulations'], 160)
        self.assertEqual(first, second)
        for source in ('iv', 'weights', 'combined'):
            metric = first['by_source'][source]['gex']
            self.assertEqual(set(metric['percentiles']), {'p10', 'p25', 'p50', 'p75', 'p90'})
            p = metric['percentiles']
            self.assertLessEqual(p['p10'], p['p25'])
            self.assertLessEqual(p['p25'], p['p50'])
            self.assertLessEqual(p['p50'], p['p75'])
            self.assertLessEqual(p['p75'], p['p90'])
            signals = metric['signals']
            self.assertAlmostEqual(sum(signals.values()), 1.0)
        roots = first['roots']
        self.assertAlmostEqual(roots['no_root'] + roots['single_root'] + roots['multiple_roots'], 1.0)
        self.assertTrue(roots['flip_conditioned_on_root'])
        self.assertEqual(roots['range'], [85.0, 115.0])
        self.assertIn('not', first['note'].lower().replace('não', 'not'))
        self.assertIn('historical_reference', first)

    def test_nonpositive_iv_draw_is_excluded_instead_of_zero(self):
        rows = self._rows()
        rows[0]["c_iv"] = 0.1
        result = inventory.simulate_inventory_uncertainty(
            {"18 dez Mensal": rows}, "16dez", 100, session_iso="2026-12-16",
            n_sims=60, spot_grid=[90, 100, 110])
        self.assertGreater(result["roots"]["invalid_simulations"], 0)
        self.assertEqual(result["roots"]["valid_simulations"], result["metrics"]["gex"]["valid_simulations"])

    def test_default_runs_two_thousand_portfolios_with_recorded_seed(self):
        result = inventory.simulate_inventory_uncertainty(
            {'18 dez Mensal': self._rows()}, '16dez', 100.0,
            session_iso='2026-12-16', rate=0.10,
            spot_grid=[95.0, 100.0, 105.0],
        )
        self.assertEqual(result['n_simulations'], 2000)
        self.assertEqual(result['seed'], inventory.DEFAULT_SIMULATION_SEED)
        self.assertEqual(set(result['stream_seeds']), {'iv', 'weights', 'combined'})

    def test_global_inversion_preserves_roots_and_flips_signal(self):
        rows = {'18 dez Mensal': self._rows()}
        common = dict(session_iso='2026-12-16', rate=0.10, n_sims=80, seed=99,
                      spot_grid=[85.0 + i for i in range(31)])
        normal = inventory.simulate_inventory_uncertainty(rows, '16dez', 100.0, **common)
        inverted = inventory.simulate_inventory_uncertainty(
            rows, '16dez', 100.0, weights={'call': -1.0, 'put': 1.0}, **common,
        )
        self.assertAlmostEqual(normal['metrics']['gex']['percentiles']['p50'],
                               -inverted['metrics']['gex']['percentiles']['p50'], places=6)
        self.assertAlmostEqual(normal['roots']['no_root'], inverted['roots']['no_root'])
        self.assertAlmostEqual(normal['roots']['multiple_roots'], inverted['roots']['multiple_roots'])
        self.assertEqual(normal['roots']['flip_percentiles'], inverted['roots']['flip_percentiles'])
        self.assertAlmostEqual(normal['metrics']['gex']['signals']['Long Gamma'],
                               inverted['metrics']['gex']['signals']['Short Gamma'])

    def test_null_weights_give_zero_metrics_and_no_root(self):
        rows = {'18 dez Mensal': self._rows()}
        result = inventory.simulate_inventory_uncertainty(
            rows, '16dez', 100.0, weights={'call': 0.0, 'put': 0.0},
            session_iso='2026-12-16', rate=0.10, n_sims=30, seed=7,
            spot_grid=[90.0, 100.0, 110.0],
        )
        self.assertTrue(result['available'])
        self.assertEqual(result['metrics']['gex']['percentiles']['p50'], 0.0)
        self.assertEqual(result['metrics']['dex']['percentiles']['p50'], 0.0)
        self.assertEqual(result['roots']['no_root'], 1.0)
        self.assertEqual(result['metrics']['gex']['signals']['Neutro'], 1.0)
        self.assertIsNone(result['roots']['flip_percentiles'])

    def test_double_simulations_are_stable_within_tolerance(self):
        rows = {'18 dez Mensal': self._rows()}
        base = dict(session_iso='2026-12-16', rate=0.10, seed=55,
                    spot_grid=[85.0 + i for i in range(31)])
        one = inventory.simulate_inventory_uncertainty(rows, '16dez', 100.0, n_sims=300, **base)
        two = inventory.simulate_inventory_uncertainty(rows, '16dez', 100.0, n_sims=600, **base)
        comparison = inventory.simulation_stability(one, two, tolerance=0.10)
        self.assertTrue(comparison['stable'], comparison['differences'])


if __name__ == '__main__':
    unittest.main()
