import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import bova11_exposure_scenarios as scenarios
import bova11_inventory as inventory
import bova11_auto as auto
import bova11_market_gamma as market
import bova11_tex_dex_vex as profiles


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


class CompensationTests(unittest.TestCase):
    def test_compensation_matches_plan_examples(self):
        self.assertEqual(scenarios.compensation([10, -10]), 1)
        self.assertEqual(scenarios.compensation([10, 10]), 0)
        self.assertIsNone(scenarios.compensation([0]))
        self.assertIsNone(scenarios.compensation([10, None]))
        self.assertIsNone(scenarios.compensation([]))


class December16CompensationTests(unittest.TestCase):
    def test_reproduces_legacy_16_december_numbers_and_removal(self):
        spot = 161.05
        tag = '16dez'
        ref = '2026-12-16'
        expiries = auto.discover_expirations(tag, '15dez')
        chains = {
            entry['label']: auto.parse_fech_csv(ROOT / 'data' / entry['fech_d'])
            for entry in expiries
        }
        static = scenarios.static_gex_scenario(chains, spot, session_iso=ref)
        self.assertAlmostEqual(static['net'] / 1e6, -31.06, delta=0.02)
        self.assertAlmostEqual(static['gross'] / 1e6, 1239.63, delta=0.02)
        self.assertAlmostEqual(static['compensation'] * 100.0, 97.49, delta=0.02)
        self.assertEqual(static['regime'], 'Short Gamma')
        removal = scenarios.removal_scenarios(chains, spot, session_iso=ref, tag=tag)
        without_18 = [item for item in removal['individual'] if item['removed'] == '18 dez Mensal'][0]
        self.assertAlmostEqual(without_18['net'] / 1e6, 13.36, delta=0.02)
        self.assertTrue(without_18['regime_inverted'])
        self.assertEqual(without_18['regime'], 'Long Gamma')
        # Retirada sequencial e hipóteses separadas.
        self.assertEqual(removal['sequential'][0]['removed_sequence'], ['18 dez Mensal'])
        self.assertIn('static_removal', removal['effects'])
        self.assertIn('time_passage', removal['effects'])
        self.assertTrue(removal['effects']['roll_hypothesis']['is_hypothesis'])
        # Concentração por DTE e GEX bruto/dia apenas para prazo positivo.
        buckets = static['dte_buckets']
        self.assertTrue(buckets)
        for bucket in buckets:
            if bucket['bucket'] in ('D0', 'N/D'):
                self.assertIsNone(bucket['gross_gex_per_day'])
            else:
                self.assertIsNotNone(bucket['gross_gex_per_day'])

    def test_roll_hypothesis_transfers_expiry_to_next(self):
        spot = 161.05
        ref = '2026-12-16'
        expiries = auto.discover_expirations('16dez', '15dez')
        chains = {entry['label']: auto.parse_fech_csv(ROOT / 'data' / entry['fech_d'])
                  for entry in expiries}
        removal = scenarios.removal_scenarios(chains, spot, session_iso=ref, tag='16dez')
        first = removal['effects']['roll_hypothesis']['items'][0]
        self.assertEqual(first['removed'], '18 dez Mensal')
        self.assertEqual(first['rolled_to'], '23 dez W4')
        self.assertTrue(first['is_hypothesis'])
        self.assertAlmostEqual(first['net'], removal['base']['net'], places=6)


class FlipStabilityTests(unittest.TestCase):
    def _profile(self, pairs):
        return [{'spot': spot, 'gex_net': value} for spot, value in pairs]

    def test_no_root_and_tangency_without_sign_change(self):
        stable = scenarios.flip_stability(self._profile([(90, 1), (100, 2), (110, 3)]), 100, gross=10)
        self.assertEqual(stable['status'], 'sem_raiz')
        self.assertEqual(stable['flips'], [])
        tangency = scenarios.flip_stability(self._profile([(90, -1), (100, 0), (110, -1)]), 100, gross=10)
        self.assertEqual(tangency['flips'], [])
        self.assertIsNone(tangency['flip'])

    def test_two_roots_nearest_tie_uses_smaller_and_distance_formulas(self):
        profile = self._profile([(90, -1), (100, 1), (120, -1)])
        result = scenarios.flip_stability(profile, 100, gross=10)
        self.assertEqual(result['flips'], [95.0, 110.0])
        self.assertEqual(result['flip'], 95.0)
        nearest = [item for item in result['roots_detail'] if item['is_nearest']][0]
        self.assertAlmostEqual(nearest['distance_brl'], -5.0)
        self.assertAlmostEqual(nearest['distance_pct'], 100.0 * (100.0 / 95.0 - 1.0))
        tie = scenarios.flip_stability(self._profile([(90, -1), (100, 1), (110, -1)]), 100, gross=10)
        self.assertEqual(tie['flips'], [95.0, 105.0])
        self.assertEqual(tie['flip'], 95.0)

    def test_gap_does_not_cross_unknown_points(self):
        profile = [{'spot': 90, 'gex_net': -1}, {'spot': 100, 'gex_net': None},
                   {'spot': 110, 'gex_net': 1}]
        self.assertEqual(scenarios.find_profile_roots(profile), [])
        result = scenarios.flip_stability(profile, 100, gross=10)
        self.assertEqual(result['flips'], [])

    def test_out_of_range_distinguished_from_insufficient_data(self):
        empty = scenarios.flip_stability([], 100, gross=10)
        self.assertEqual(empty['status'], 'dados_insuficientes')
        outside = scenarios.flip_stability(self._profile([(90, -1), (110, 1)]), 150, gross=10)
        self.assertEqual(outside['status'], 'fora_da_faixa')
        self.assertFalse(outside['in_range'])
        self.assertTrue(outside['flips'])

    def test_refine_grid_near_crossing_improves_root(self):
        # f(s) = s² − 101² tem raiz em 101; interpolação linear em [100,110] erra.
        def evaluator(spots):
            return [{'spot': s, 'gex_net': s * s - 101.0 ** 2} for s in spots]
        coarse = [{'spot': 95.0, 'gex_net': 95.0 ** 2 - 101.0 ** 2},
                  {'spot': 115.0, 'gex_net': 115.0 ** 2 - 101.0 ** 2}]
        unrefined = scenarios.find_profile_roots(coarse)[0]
        refined = scenarios.refine_profile_roots(coarse, evaluator=evaluator)[0]
        self.assertGreater(abs(unrefined - 101.0), 0.2)
        self.assertLess(abs(refined - 101.0), 0.05)

    def test_elasticity_suppressed_at_one_percent_of_gross_and_rule_explicit(self):
        profile = self._profile([(90, -10), (110, 10)])
        # GEX linear: GEX(110)=10, inclinação=1. Bruto=1000 → |líquido|=1% do bruto → suprime.
        suppressed = scenarios.flip_stability(profile, 110, gross=1000)
        self.assertIsNone(suppressed['elasticity'])
        self.assertTrue(suppressed['elasticity_suppressed'])
        self.assertIn('1%', suppressed['elasticity_suppression_reason'])
        allowed = scenarios.flip_stability(profile, 110, gross=100)
        self.assertAlmostEqual(allowed['elasticity'], 110.0 * 1.0 / 10.0)
        self.assertFalse(allowed['elasticity_suppressed'])

    def test_pair_roots_marks_appeared_disappeared_and_shift(self):
        prev_profile = self._profile([(90, -1), (100, 1)])
        curr_profile = self._profile([(90, -1), (110, 1)])
        pairing = scenarios.pair_flip_roots(prev_profile, curr_profile, prev_spot=100, curr_spot=100, tolerance=6.0)
        self.assertEqual(len(pairing['pairs']), 1)
        pair = pairing['pairs'][0]
        self.assertEqual(pair['status'], 'paired')
        self.assertAlmostEqual(pair['shift_brl'], 5.0)
        appeared = scenarios.pair_flip_roots(
            self._profile([(90, 1), (100, 2), (110, 3)]),
            self._profile([(90, -1), (100, 1), (110, 2)]),
            prev_spot=100, curr_spot=100,
        )
        self.assertTrue(appeared['appeared'])
        disappeared = scenarios.pair_flip_roots(
            self._profile([(90, -1), (100, 1), (110, 2)]),
            self._profile([(90, 1), (100, 2), (110, 3)]),
            prev_spot=100, curr_spot=100,
        )
        self.assertTrue(disappeared['disappeared'])

    def test_nearest_root_switch_between_sessions_is_tracked(self):
        prev_profile = self._profile([(90, -1), (100, 1), (110, -1), (120, 1)])
        curr_profile = self._profile([(90, -1), (98, 1), (110, -1), (120, 1)])
        prev_result = scenarios.flip_stability(prev_profile, 98, gross=10)
        curr_result = scenarios.flip_stability(curr_profile, 98, gross=10)
        self.assertNotEqual(prev_result['flip'], curr_result['flip'])
        pairing = scenarios.pair_flip_roots(prev_profile, curr_profile, prev_spot=98, curr_spot=98)
        self.assertTrue(pairing['pairs'])
        self.assertTrue(any(pair['status'] == 'paired' for pair in pairing['pairs']))

    def test_model_stability_and_sensitivity_with_complete_rows(self):
        rows = {'18 dez Mensal': synthetic_rows()}
        stability = scenarios.model_flip_stability(rows, '16dez', 100.0, session_iso='2026-12-16', rate=0.10)
        self.assertEqual(stability['status'], 'ok')
        self.assertIsNotNone(stability['flip'])
        self.assertTrue(stability['flips'])
        self.assertIn('elasticity_suppression_rule', stability)
        self.assertIn('data_range', stability)
        sensitivity = scenarios.flip_sensitivity(
            rows, '16dez', 100.0, session_iso='2026-12-16', rate=0.10,
        )
        self.assertIn('base', sensitivity['scenarios'])
        self.assertIn('iv_-2pp', sensitivity['scenarios'])
        self.assertIn('iv_+2pp', sensitivity['scenarios'])
        self.assertIn('time_after_1d', sensitivity['scenarios'])
        self.assertIn('time_before_1d', sensitivity['scenarios'])
        self.assertIn('oi_top_minus_20pct', sensitivity['scenarios'])
        self.assertIn('oi_top_plus_20pct', sensitivity['scenarios'])
        self.assertTrue(sensitivity['top_oi_strikes'])
        self.assertGreaterEqual(sensitivity['flip_dispersion']['n_finite'], 1)
        self.assertIn('inversion_vs_base_pct', sensitivity)


class HedgeSimulatorTests(unittest.TestCase):
    def test_unknown_oi_blocks_hedge_and_holidays_are_skipped(self):
        self.assertEqual(scenarios.trading_day_dates("2026-12-23")[1], "2026-12-28")
        rows = [{"strike": 100, "c_oi": None, "p_oi": 30, "p_iv": 20}]
        result = scenarios.build_hedge_simulator({"18 dez Mensal": rows}, "16dez", 100,
                                                 session_iso="2026-12-16")
        self.assertFalse(result["initial"]["complete"])
        self.assertTrue(all(c["hedge_cotas"] is None for c in result["cells"]))

    def test_grid_size_units_and_zero_hedge_without_shock_at_d(self):
        rows = {
            '23 dez W4': synthetic_rows(),
            '15 jan Mensal': synthetic_rows(),
        }
        hedge = scenarios.build_hedge_simulator(
            rows, '16dez', 100.0, session_iso='2026-12-16', rate=0.10,
        )
        self.assertTrue(hedge['available'])
        self.assertEqual(hedge['spot_shifts_pct'], [-3.0, -2.0, -1.0, 0.0, 1.0, 2.0, 3.0])
        self.assertEqual(hedge['iv_shifts_pp'], [-2.0, 0.0, 2.0])
        self.assertEqual(hedge['horizons_days'], [0, 1, 2, 3])
        self.assertEqual(len(hedge['cells']), 7 * 3 * 4)
        cell = [c for c in hedge['cells']
                if c['horizon_days'] == 0 and c['iv_shift_pp'] == 0 and c['spot_shift_pct'] == 0][0]
        self.assertTrue(cell['complete'])
        self.assertAlmostEqual(cell['hedge_cotas'], 0.0, places=9)
        self.assertAlmostEqual(cell['hedge_brl'], 0.0, places=9)
        for item in hedge['cells']:
            if item['complete'] and item['hedge_cotas'] is not None:
                self.assertAlmostEqual(item['hedge_brl'], item['hedge_cotas'] * item['spot_sim'])
        self.assertTrue(any('Exercício antecipado' in note for note in hedge['notes']))
        self.assertTrue(any('não são somados novamente' in note for note in hedge['notes']))

    def test_expired_expiry_is_dropped_after_horizon_and_incomplete_cells_flagged(self):
        rows = {'18 dez Mensal': synthetic_rows()}
        hedge = scenarios.build_hedge_simulator(
            rows, '16dez', 100.0, session_iso='2026-12-16', rate=0.10,
        )
        at_expiry = [c for c in hedge['cells'] if c['horizon_days'] == 3][0]
        self.assertIn('18 dez Mensal', at_expiry['dropped_expiries'])
        self.assertEqual(at_expiry['active_contracts'], 0)
        incomplete_rows = {'18 dez Mensal': [
            {'strike': 100.0, 'c_oi': 1000, 'p_oi': 0, 'c_iv': None, 'p_iv': None},
        ]}
        incomplete = scenarios.build_hedge_simulator(
            incomplete_rows, '16dez', 100.0, session_iso='2026-12-16', rate=0.10,
        )
        self.assertTrue(incomplete['available'])
        self.assertFalse(incomplete['initial']['complete'])
        self.assertTrue(all(not cell['complete'] for cell in incomplete['cells']))
        self.assertTrue(all(cell['hedge_cotas'] is None for cell in incomplete['cells']))


class IntegrationHtmlTests(unittest.TestCase):
    def test_market_html_contains_stability_and_expiry_scenario_sections(self):
        curve = {180.0: {'call': 10.0, 'put': -3.0, 'net': 7.0}}
        model = {
            'flip': 180.0, 'flips': [180.0], 'profile': [{'spot': 180.0, 'gex_net': 0.0}],
            'iv_coverage': 1.0, 'regime': 'Long Gamma',
            'stability': {
                'status': 'ok', 'data_range': [170, 190], 'flip': 180.0, 'flips': [180.0],
                'roots_detail': [{'root': 180.0, 'is_nearest': True, 'distance_brl': -10.0,
                                  'distance_pct': -5.26, 'slope': 0.1, 'crossing_direction': 1}],
                'elasticity': 1.5, 'elasticity_suppressed': False,
                'elasticity_suppression_rule': 'suprimir quando |líquido| ≤ 1% do bruto',
                'pairing': {'pairs': [{'status': 'paired', 'prev_root': 181.0,
                                       'curr_root': 180.0, 'shift_brl': -1.0}]},
            },
        }
        payload = {
            'collection_warning': {'missing_expiries': [], 'empty_expiries': []},
            'asset': 'BOVA11', 'ref_date': '2026-12-16', 'ref_display': '16/12/2026',
            'expiry_dates': {},
            'curves': {'AGREGADO': market.to_curve_payload(curve, 190.0, model)},
            'expiry_scenarios': {
                'static': {
                    'spot': 190.0, 'net': 7.0, 'gross': 13.0, 'compensation': 0.46,
                    'regime': 'Long Gamma', 'walls': {'call': None, 'put': None},
                    'dte_buckets': [],
                },
                'removal': {'individual': [], 'sequential': []},
            },
            'flip_sensitivity': {'scenarios': {'base': {'flip': 180.0, 'regime': 'Long Gamma', 'status': 'ok'}}},
        }
        html = market.build_html(payload)
        self.assertIn('Compensação e retirada de vencimentos', html)
        self.assertIn('Estabilidade do flip', html)
        self.assertIn('Elasticidade S×GEX′/GEX', html)
        self.assertIn('Raiz GEX(S)', html)

    def test_tex_html_shows_hedge_matrix_and_flags_incomplete(self):
        rows = {'18 dez Mensal': synthetic_rows()}
        hedge = scenarios.build_hedge_simulator(
            rows, '16dez', 100.0, session_iso='2026-12-16', rate=0.10,
        )
        profile = profiles.build_unified_spot_profile(
            rows['18 dez Mensal'], '18 dez Mensal', '16dez', [95.0, 100.0, 105.0],
            spot_ref=100.0, rate=0.10, session_iso='2026-12-16',
        )
        estimated = profiles.estimated_profile_bundle(
            rows, '16dez', 100.0, [95.0, 100.0, 105.0], [], session_iso='2026-12-16',
        )
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / 'bova11_tex_dex_vex_15dez_vs_16dez.html'
            html = profiles.generate_html(
                profile, {'avg_iv_d': None, 'avg_iv_d1': None, 'iv_direction': None},
                '15dez', '16dez', '15/Dez/2026', '16/Dez/2026', 99.0, 100.0,
                {'18 dez Mensal': profile}, ['18 dez Mensal'],
                estimated=estimated, output_file=report, hedge=hedge,
            )
        self.assertIn('Simulador de hedge incremental', html)
        self.assertIn('HEDGE = ', html)
        self.assertIn('Exercício antecipado e rolagem não são simulados', html)
        self.assertIn('Gamma, Vanna e Charm não são somados novamente', html)
        self.assertIn('hedge_cotas', html)
        self.assertNotIn('__', html)

    def test_auto_html_shows_compensation_and_withdrawal_section(self):
        exp_list = [{'key': 'V1', 'name': '18 dez Mensal', 'color': 'red', 'mp': 100,
                     'exp_date': '2026-12-18', 'dte': 2, 'gross_share_pct': 100.0,
                     'net_contribution_pct': 100.0, 'iv_c_atm': 20.0, 'div_c_atm': 0.0,
                     'iv_p_atm': 20.0, 'div_p_atm': 0.0, 'pcr_oi': 1.0, 'dpcr_oi': 0.0,
                     'pcr_vol': 1.0, 'dpcr_vol': 0.0, 'coi': 10, 'poi': 10, 'dcoi': 0,
                     'dpoi': 0, 'cvol': 10, 'pvol': 10, 'd_cvol': 0, 'd_pvol': 0, 'd_tvol': 0}]
        gex_exp = {'V1': {'strikes': [{'s': 100, 'c': 1, 'p': 1, 'n': 2}], 'net': 2,
                          'exp_date': '2026-12-18', 'dte': 2, 'gross_share_pct': 100.0,
                          'net_contribution_pct': 100.0, 'flip': None, 'dom_s': 100,
                          'dom_n': 2, 'regime': 'Indisponível', 'iv_coverage': 1.0,
                          'gamma_coverage': 1.0, 'oi_total': 20},
                   'AGG': {'iv_coverage': 1.0, 'gamma_coverage': 1.0,
                           'regime': 'Indisponível', 'missing_expiries': [], 'flips': []}}
        chain_rows = {'18 dez Mensal': synthetic_rows()}
        static = scenarios.static_gex_scenario(chain_rows, 100.0, session_iso='2026-12-16')
        removal = scenarios.removal_scenarios(chain_rows, 100.0, session_iso='2026-12-16', tag='16dez')
        with tempfile.TemporaryDirectory() as folder, patch.object(auto, 'OUTPUT_DIR', folder):
            auto.generate_html2(
                json.dumps(exp_list), json.dumps([{'s': 100, 'c': 1, 'p': 1, 'n': 2}]),
                json.dumps(gex_exp), json.dumps(['V1']), json.dumps(['18 dez Mensal']),
                {'V1': 2}, 2, None, {'s': 100, 'n': 2}, 100.0, '15dez', '16dez',
                '15/Dez', '16/Dez', reference_year='2026',
                coverage_json=json.dumps({'missing_expiries': [], 'iv_coverage': 1.0,
                                          'gamma_coverage': 1.0}),
                gex_scenarios_json=json.dumps({'static': static, 'removal': removal}),
            )
            html = Path(folder, 'bova11_gex_pro_15dez_vs_16dez.html').read_text(encoding='utf-8')
        self.assertIn('Bruto antes do strike e retirada de vencimentos', html)
        self.assertIn('Retirada isolada', html)
        self.assertIn('GEX bruto/dia', html)
        self.assertIn('GEX_SCENARIOS', html)


if __name__ == '__main__':
    unittest.main()
