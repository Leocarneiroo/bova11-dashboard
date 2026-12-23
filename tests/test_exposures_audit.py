import json
import os
import re
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import bova11_tex_dex_vex as tex
import bova11_market_gamma as market
import bova11_greek_secondary as secondary


def write_option_csv(folder, filename, strike=100.0, tag_time=None):
    """CSV mínimo de 23 colunas aceito pelo parser B3."""
    header = ['Header'] * 23
    row = ['0'] * 23
    row[0], row[22] = 'BOVAL100', 'BOVAX100'
    row[2], row[20], row[11] = '100', '50', str(strike)
    row[3], row[19] = '0,5', '-0,5'
    row[4], row[18] = '0,02', '0,02'
    row[5], row[17] = '-0,1', '-0,1'
    row[6], row[16] = '0,2', '0,2'
    row[7], row[15] = '20,0', '22,0'
    path = Path(folder) / filename
    path.write_text(';'.join(header) + '\n' + ';'.join(row) + '\n', encoding='latin-1')
    if tag_time is not None:
        os.utime(path, (tag_time, tag_time))
    return path


class ExposureDateOrderingTests(unittest.TestCase):
    def test_expiry_sorting_crosses_year_and_labels_include_year(self):
        labels = ['15 jan Mensal', '8 jan W1', '30 dez W5', '23 dez W4', '18 dez Mensal']
        ordered = sorted(labels, key=lambda label: tex.expiry_sort_key(label, '2026-12-16'))
        self.assertEqual(ordered, ['18 dez Mensal', '23 dez W4', '30 dez W5', '8 jan W1', '15 jan Mensal'])
        self.assertEqual(tex.parse_vencimento_for_sort('8 jan W1', '2026-12-16'), (2027, 1, 8))
        self.assertEqual(tex.format_date_label('16dez', '2026-12-16'), '16/Dez/2026')
        self.assertEqual(tex.format_date_label('2jan', '2027-01-02'), '2/Jan/2027')

    def test_tex_discovery_orders_expiries_by_resolved_iso_date(self):
        with tempfile.TemporaryDirectory() as folder:
            ts = datetime(2026, 12, 16, 18).timestamp()
            for label in ('8 jan W1', '30 dez W5', '18 dez Mensal'):
                write_option_csv(folder, f'venc {label} fechamento (16dez).csv', tag_time=ts)
            with patch.object(tex, 'DATA_DIR', folder):
                chosen = tex.discover_expirations('16dez')
                self.assertEqual(list(chosen), ['18 dez Mensal', '30 dez W5', '8 jan W1'])
                self.assertEqual(tex.tag_session_iso('16dez'), '2026-12-16')

    def test_market_discovers_and_sorts_expiries_chronologically(self):
        with tempfile.TemporaryDirectory() as folder:
            for label in ('8 jan W1', '23 dez W4', '18 dez Mensal'):
                write_option_csv(folder, f'venc {label} fechamento (16dez).csv')
            found = market.discover_expiries_for_tag(folder, '16dez', '2026-12-16')
            self.assertEqual([item['label'] for item in found],
                             ['18 dez Mensal', '23 dez W4', '8 jan W1'])

    def test_secondary_session_and_expiry_dates_do_not_hardcode_year(self):
        with tempfile.TemporaryDirectory() as folder:
            dec = write_option_csv(folder, 'venc 8 jan W1 fechamento (31dez).csv',
                                   tag_time=datetime(2026, 12, 31, 18).timestamp())
            jan = write_option_csv(folder, 'venc 15 jan Mensal fechamento (2jan).csv',
                                   tag_time=datetime(2027, 1, 2, 18).timestamp())
            history = Path(folder) / 'spot_history.json'
            history.write_text(json.dumps({
                '2026-12-31': {'spot': 160.0},
                '2027-01-02': {'spot': 161.0},
            }), encoding='utf-8')
            d1, d2, spots = secondary.discover_sessions(folder, str(history))
            self.assertTrue(dec.exists() and jan.exists())
        self.assertEqual(d1, date(2026, 12, 31))
        self.assertEqual(d2, date(2027, 1, 2))
        self.assertEqual(spots[d1], 160.0)
        self.assertEqual(spots[d2], 161.0)
        self.assertEqual(secondary.expiry_date('8 jan W1', date(2026, 12, 16)), date(2027, 1, 8))
        self.assertEqual(secondary.expiry_display('8 jan W1', date(2026, 12, 16)),
                         '8 jan W1 (08/01/2027)')


class ExposureUnitsAndSeparationTests(unittest.TestCase):
    def test_metadata_declares_units_origin_and_coverage_for_each_greek(self):
        metadata = tex.exposure_metadata()
        units = metadata['units']
        for key in ('gex', 'dex_retail', 'dex_fm', 'vex', 'vega', 'tex', 'cex'):
            self.assertIn(key, units)
            for field in ('greek', 'label', 'unit', 'formula', 'origin'):
                self.assertTrue(units[key][field], (key, field))
        self.assertIn('não Vega', units['vex']['warning'])
        self.assertIn('1,00', units['vex']['unit'])
        self.assertIn('0,01', units['vex']['unit'])
        self.assertIn('R$', units['vega']['unit'])
        self.assertIn('cotas', units['dex_retail']['unit'])
        self.assertIn('delta financeiro', units['dex_retail']['unit'])
        self.assertIn('dia', units['tex']['unit'])
        self.assertIn('dia', units['cex']['unit'])
        self.assertIn('observado', metadata['coverage_policy'])
        self.assertIn('nunca vira zero', metadata['coverage_policy'])

    def test_vex_is_vanna_and_vega_is_separate_money_exposure(self):
        rows = [{'strike': 100.0, 'c_oi': 1000.0, 'p_oi': 500.0, 'c_iv': 20.0, 'p_iv': 25.0}]
        profile = tex.build_unified_spot_profile(
            rows, '18 dez Mensal', '16dez', [100.0], spot_ref=100.0, rate=0.0,
            session_iso='2026-12-16')
        row = profile[0]
        t = tex._resolve_session_and_expiry_t('18 dez Mensal', '16dez', '2026-12-16')
        call_vanna = tex.bs_vanna(100.0, 100.0, .20, t, 0.0, 0.0)
        call_vega = tex._bs_vega(100.0, 100.0, .20, t, 0.0, 0.0)
        self.assertAlmostEqual(row['vex_call'], call_vanna * 1000.0, places=9)
        self.assertAlmostEqual(row['vega_call'], call_vega * 1000.0, places=9)
        self.assertNotAlmostEqual(row['vex_call'], row['vega_call'], places=3)
        # Unidade documentada: 1 p.p. = 0,01 de 1,00 de volatilidade decimal.
        self.assertAlmostEqual(row['vega_call'] * 0.01, call_vega * 1000.0 * 0.01, places=12)
        self.assertIn('vega_net', row)
        vega_profile = tex.build_vega_profile(rows, '18 dez Mensal', '16dez', [100.0], spot_ref=100.0, rate=0.0)
        self.assertEqual(set(vega_profile[0]), {'spot', 'vega_call', 'vega_put', 'vega_net'})
        # IV ausente permanece desconhecida, sem virar zero.
        missing = tex.build_unified_spot_profile(
            [{'strike': 100.0, 'c_oi': 1000.0, 'p_oi': 500.0, 'c_iv': None, 'p_iv': None}],
            '18 dez Mensal', '16dez', [100.0], spot_ref=100.0, rate=0.0, session_iso='2026-12-16')[0]
        self.assertIsNone(missing['vega_net'])
        self.assertIsNone(missing['vex_net'])
        self.assertIsNone(missing['gex_net'])

    def test_market_separates_static_and_modeled_without_filling_gaps(self):
        curve = {180.0: {'call': 10.0, 'put': -3.0, 'net': 7.0},
                 200.0: {'call': 25.0, 'put': -5.0, 'net': 20.0}}
        model_incomplete = {'flip': None, 'flips': [], 'profile': [], 'iv_coverage': 0.5, 'regime': 'Indisponível'}
        payload = market.to_curve_payload(curve, 190.0, model_incomplete)
        self.assertEqual(payload['gamma_atual'], 27.0)
        self.assertEqual(payload['static']['gamma_atual'], 27.0)
        self.assertIsNotNone(payload['static_regime'])
        self.assertIsNone(payload['flip'])
        self.assertIsNone(payload['modeled']['flip'])
        self.assertEqual(payload['modeled']['iv_coverage'], 0.5)
        self.assertIn('Cobertura de IV', payload['modeled']['flip_unavailable_reason'])
        self.assertNotEqual(payload['static']['method'], payload['modeled']['method'])

        model_complete = {
            'flip': 191.2, 'flips': [191.2, 198.0],
            'profile': [{'spot': 180.0, 'gex_net': -1.0}, {'spot': 200.0, 'gex_net': 1.0}],
            'iv_coverage': 1.0, 'regime': 'Long Gamma',
        }
        other = market.to_curve_payload(
            {190.0: {'call': 1.0, 'put': -2.0, 'net': -1.0}}, 190.0, model_complete)
        self.assertEqual(other['static_regime'], 'Short Gamma')
        self.assertEqual(other['model_regime'], 'Long Gamma')
        self.assertEqual(other['modeled']['flip'], 191.2)
        self.assertEqual(other['modeled']['flips'], [191.2, 198.0])
        # Compatibilidade das chaves planas antigas.
        self.assertEqual(other['regime'], 'Short Gamma')
        self.assertEqual(other['flip'], 191.2)

    def test_market_html_labels_static_and_modeled_and_mobile_fallback(self):
        curve = {180.0: {'call': 10.0, 'put': -3.0, 'net': 7.0}}
        payload = market.to_curve_payload(curve, 190.0)
        html = market.build_html({
            'collection_warning': {'missing_expiries': [], 'empty_expiries': []},
            'asset': 'BOVA11', 'ref_date': '2026-12-16', 'ref_display': '16/12/2026',
            'expiry_dates': {}, 'curves': {'AGREGADO': payload},
        })
        self.assertIn('GEX estático por strike', html)
        self.assertIn('GEX modelado por spot', html)
        self.assertIn('chart.js@4.4.0', html)
        self.assertIn('overflow-x:hidden', html)
        self.assertIn('min-height:44px', html)
        self.assertIn('id="fallback"', html)
        self.assertIn('showFallback', html)
        self.assertIn('Biblioteca de gráficos externa', html)
        self.assertIn('flip_unavailable_reason', html)
        self.assertNotIn('tendem a estabilizar', html.lower())
        self.assertNotIn('amplificar', html.lower())

    def test_tex_html_has_one_greek_at_a_time_units_fallback_and_order(self):
        rows = [{'strike': 100.0, 'c_oi': 1000.0, 'p_oi': 500.0, 'c_iv': 20.0, 'p_iv': 22.0}]
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(tex, 'DATA_DIR', folder), patch.object(tex, 'tag_session_iso', return_value='2026-12-16'):
                profile_dec = tex.build_unified_spot_profile(
                    rows, '18 dez Mensal', '16dez', [100.0, 101.0], spot_ref=100.0,
                    rate=0.0, session_iso='2026-12-16')
                profile_jan = tex.build_unified_spot_profile(
                    rows, '8 jan W1', '16dez', [100.0, 101.0], spot_ref=100.0,
                    rate=0.0, session_iso='2026-12-16')
                agg = tex.aggregate_spot_profiles([profile_dec, profile_jan])
                context = {'avg_iv_d': 21.0, 'avg_iv_d1': 20.0, 'iv_direction': 'stable'}
                report = Path(folder) / 'perfis_15dez_vs_16dez.html'
                html = tex.generate_html(
                    agg, context, '15dez', '16dez', '15/Dez/2026', '16/Dez/2026',
                    99.0, 100.0,
                    {'18 dez Mensal': profile_dec, '8 jan W1': profile_jan},
                    ['8 jan W1', '18 dez Mensal'], estimated={}, output_file=report,
                )
            files = json.loads(re.search(r'const EXPIRY_FILES = (.*);', html)[1])
            keys = json.loads(re.search(r'const EXP_KEYS = (.*);', html)[1])
            dates = json.loads(re.search(r'const EXPIRY_DATES = (.*);', html)[1])
            metadata = json.loads(re.search(r'const EXPOSURE_METADATA = (.*);', html)[1])
            agg_profile = json.loads(re.search(r'const AGG_PROFILE = (.*);', html)[1])
            self.assertEqual(keys, ['18 dez Mensal', '8 jan W1'])
            self.assertEqual(dates['8 jan W1'], '2027-01-08')
            self.assertEqual(set(files), {'18 dez Mensal', '8 jan W1'})
            self.assertEqual(len(list(Path(folder).glob('*.expiry-*.js'))), 2)
            self.assertNotIn('1000.0', html)  # dados por vencimento ficam nos scripts
            self.assertIn('observado_vs_estimado', metadata)
            self.assertIn('vega_net', agg_profile['observed'][0])
            self.assertIn('VEX aqui é Vanna, não Vega', html)
            self.assertIn('Vega — Exposição a Volatilidade', html)
            self.assertIn('Perfil estimado com IV interpolada', html)
            self.assertIn('class="chart-section greek-panel"', html)
            self.assertGreaterEqual(html.count('class="chart-fallback"'), 6)
            self.assertIn('aria-selected="true" aria-controls="panel-gex"', html)
            self.assertIn('min-height:44px', html)
            self.assertIn('overflow-x:hidden', html)
            self.assertIn('chart.js@4.4.0', html)
            self.assertNotIn('__', html)
            lower = html.lower()
            for forbidden in ('comprar volatilidade', 'vender volatilidade', 'setup ideal',
                              'long straddle', 'short straddle', 'suporte mecânico',
                              'tendem a comprar', 'tendem a vender'):
                self.assertNotIn(forbidden, lower)

    def test_secondary_units_report_dates_and_non_causal_language(self):
        row = {'label': '18 dez Mensal', 'T': 2, 'strike': 100.0,
               'call_oi': 100.0, 'call_iv': 20.0, 'put_oi': 50.0, 'put_iv': 22.0}
        jan = {'label': '8 jan W1', 'T': 23, 'strike': 100.0,
               'call_oi': 100.0, 'call_iv': 20.0, 'put_oi': 50.0, 'put_iv': 22.0}
        a1 = secondary.analyse([row], 100.0)
        a2 = secondary.analyse([row, jan], 101.0)
        self.assertGreater(abs(a2['total']['vega']), 0)
        self.assertGreater(abs(a2['total']['vanna']), 0)
        self.assertNotAlmostEqual(a2['total']['vega'], a2['total']['vanna'], places=3)
        g = secondary.bs_secondary(100.0, 100.0, 0.20, 30 / 365)
        self.assertGreater(abs(g['vega']), 0)
        self.assertGreater(abs(g['vanna']), 0)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'report.md'
            secondary.build_report(
                a1, a2, str(path),
                d1=date(2026, 12, 15), d2=date(2026, 12, 16),
                spots={date(2026, 12, 15): 100.0, date(2026, 12, 16): 101.0},
            )
            report = path.read_text(encoding='utf-8')
        self.assertIn('15/12/2026', report)
        self.assertIn('16/12/2026', report)
        self.assertIn('Vanna', report)
        self.assertIn('Vega', report)
        self.assertIn('Vanna não é Vega', report)
        self.assertIn('pendente de confirmação', report)
        self.assertIn('8 jan W1 (08/01/2027)', report)
        self.assertLess(report.index('18 dez Mensal'), report.index('8 jan W1 (08/01/2027)'))
        self.assertNotIn('amplificando movimentos', report)
        self.assertIn('não identifica posição de dealer', report)
        self.assertIn('nem prevê direção do spot', report)

    def test_secondary_report_reports_unavailable_without_iv(self):
        row = {'label': '18 dez Mensal', 'T': 2, 'strike': 100.0,
               'call_oi': 100.0, 'call_iv': 20.0, 'put_oi': 50.0, 'put_iv': 22.0}
        no_iv = {'label': '21 dez Mensal', 'T': 2, 'strike': 100.0,
                 'call_oi': 100.0, 'call_iv': None, 'put_oi': 50.0, 'put_iv': None}
        a1 = secondary.analyse([row], 100.0)
        a2 = secondary.analyse([no_iv], 101.0)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'report.md'
            secondary.build_report(
                a1, a2, str(path),
                d1=date(2026, 12, 18), d2=date(2026, 12, 21),
                spots={date(2026, 12, 18): 100.0, date(2026, 12, 21): 101.0},
            )
            report = path.read_text(encoding='utf-8')
        self.assertIn('indisponíveis', report)
        self.assertIn('não são preenchidos com zero', report)
        self.assertIn('Referência histórica de **18/12/2026** (não é 21/12/2026)', report)
        self.assertIn('Sem IV observada em 21/12/2026', report)

    def test_secondary_report_marks_previous_session_unavailable_without_iv(self):
        row = {'label': '18 dez Mensal', 'T': 2, 'strike': 100.0,
               'call_oi': 100.0, 'call_iv': 20.0, 'put_oi': 50.0, 'put_iv': 22.0}
        no_iv = {'label': '21 dez Mensal', 'T': 2, 'strike': 100.0,
                 'call_oi': 100.0, 'call_iv': None, 'put_oi': 50.0, 'put_iv': None}
        a1 = secondary.analyse([no_iv], 101.0)
        a2 = secondary.analyse([row], 100.0)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'report.md'
            secondary.build_report(
                a1, a2, str(path),
                d1=date(2026, 12, 21), d2=date(2026, 12, 22),
                spots={date(2026, 12, 21): 101.0, date(2026, 12, 22): 100.0},
            )
            report = path.read_text(encoding='utf-8')
        self.assertIn('Em **21/12/2026** nenhum contrato com OI tem IV observada', report)
        self.assertIn('| CEX — charm/dia × OI (cotas/dia) | N/D |', report)
        self.assertIn('estava indisponível em 21/12/2026 (sem IV observada)', report)
        self.assertIn('| 22/12/2026 |', report)
        self.assertNotIn('| CEX — charm/dia × OI (cotas/dia) | +0.000M |', report)


if __name__ == '__main__':
    unittest.main()
