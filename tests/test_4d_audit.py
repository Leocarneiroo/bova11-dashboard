import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import bova11_diagnostico_4d as diagnostic


def write_close_csv(folder, tag="16dez", expiry="18 dez Mensal"):
    path = os.path.join(folder, f"venc {expiry} fechamento ({tag}).csv")
    month_codes = {
        "jan": ("A", "M"), "fev": ("B", "N"), "mar": ("C", "O"),
        "abr": ("D", "P"), "mai": ("E", "Q"), "jun": ("F", "R"),
        "jul": ("G", "S"), "ago": ("H", "T"), "set": ("I", "U"),
        "out": ("J", "V"), "nov": ("K", "W"), "dez": ("L", "X"),
    }
    month_token = expiry.split()[1].lower()[:3]
    call_letter, put_letter = month_codes.get(month_token, ("L", "X"))
    call_code = f"BOVA{call_letter}"
    put_code = f"BOVA{put_letter}"
    rows = []
    for strike, call_oi, put_oi in ((180, 1000, 4000), (190, 3000, 1500), (200, 800, 900)):
        row = ["0"] * 23
        row[0], row[22] = f"{call_code}{strike}", f"{put_code}{strike}"
        row[2], row[20], row[11] = str(call_oi), str(put_oi), str(strike)
        row[3], row[19] = "0,5", "-0,5"
        row[4], row[18] = "0,02", "0,02"
        row[5], row[17], row[6], row[16] = "-0,1", "-0,1", "0,2", "0,2"
        row[7], row[15] = "20,0", "20,0"
        rows.append(";".join(row))
    with open(path, "w", encoding="latin-1") as fh:
        fh.write(";".join(["Header"] * 23) + "\n" + "\n".join(rows) + "\n")
    return path


def make_per_strike(**overrides):
    data = {
        "strikes": [180, 190, 200],
        "gex_net": [-2_000_000.0, 1_000_000.0, -500_000.0],
        "dex_net": [-10_000_000.0, 5_000_000.0, -2_000_000.0],
        "vex_net": [10_000_000.0, -4_000_000.0, 2_000_000.0],
        "tex_net": [-1_000_000.0, -500_000.0, -250_000.0],
        "gex_call": [1.0, 1.0, 1.0],
        "gex_put": [1.0, 1.0, 1.0],
        "coverage": {"gamma": 1.0, "delta": 1.0, "vega": 1.0, "theta": 1.0},
        "gamma_model": {"iv_coverage": 0.78, "flip": None},
        "collection_warning": {
            "missing_expiries": [],
            "empty_expiries": [],
            "expired_expiries": [],
        },
    }
    data.update(overrides)
    return data


def render_complete(**kwargs):
    params = dict(
        ref_date="2026-12-16",
        ref_tag="16dez",
        spot_d=161.05,
        spot_d1=160.30,
        total_gex=-31.06,
        total_dex=-4090.0,
        total_vex=1847.0,
        total_tex=-25.46,
        gex_descoberto=88.34,
        gamma_flip=None,
        sig_gex="SHORT",
        sig_dex="NEG",
        sig_vex="ALTO",
        sig_tex="ALTO",
        scenario_key=("SHORT", "NEG", "ALTO", "ALTO"),
        per_strike=make_per_strike(),
        strategy_suggestions=[{"title": "Compra de Call"}],
    )
    params.update(kwargs)
    return diagnostic.build_html(**params)


class FourDAuditTests(unittest.TestCase):
    def test_presentation_removes_direction_force_dealers_and_strategy_claims(self):
        html = render_complete()
        forbidden = [
            "Crash Iminente", "Iminente", "FORTE", "Direção Provável",
            "Força do Sinal", "Dealer", "dealer", "Estrutura Ideal",
            "O Que Evitar", "Sugestão de Strikes", "Compra de Call",
            "Venda de Put", "Broken Wing", "Collar", "Squeeze",
            "Alta Técnica", "Tendência", "Estratégia", "strategy",
        ]
        for phrase in forbidden:
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, html)
        self.assertIn("Cenário condicional observado", html)
        self.assertIn("não previsão de direção, força ou probabilidade", html.lower())
        self.assertIn("Não há direção, força ou probabilidade validadas", html)
        self.assertIn("não representa posição observada de participantes", html)
        self.assertIn("GEX negativo", html)
        self.assertIn("DEX negativo", html)
        self.assertIn("Acima do corte", html)

    def test_method_units_and_coverage_are_explicit(self):
        html = render_complete()
        self.assertIn("Método, unidades e limites", html)
        self.assertIn("Cobertura e ressalvas", html)
        self.assertIn("R$ mi por movimento de 1% no spot", html)
        self.assertIn("delta financeiro", html)
        self.assertIn("Σ(vega × OI)", html)
        self.assertIn("vega, não vanna", html)
        self.assertIn("não é delta em cotas", html)
        self.assertIn("escala do provedor não confirmada", html)
        self.assertIn("+1 ponto percentual equivale a 0,01", html)
        self.assertIn("+18,47 mi", html)
        self.assertIn("Σ(theta × OI)", html)
        self.assertIn("base diária do arquivo", html)
        self.assertIn("R$ 161,05", html)
        self.assertIn("+0,47%", html)
        self.assertIn("-31,06 mi", html)
        self.assertIn("+1,85 bi", html)
        self.assertIn("Gamma", html)
        self.assertIn("100,0%", html)
        self.assertIn("IV na curva modelada", html)
        self.assertIn("78,0%", html)
        self.assertNotIn("161.05", html)
        self.assertNotIn("R$/ponto de IV", html)

    def test_matrix_is_collapsed_research_detail_with_coverage_and_frequency(self):
        html = render_complete()
        self.assertIn('<details class="research-detail">', html)
        self.assertIn("Matriz de pesquisa 4D", html)
        self.assertIn("detalhe descritivo", html)
        self.assertIn("não é tabela de probabilidades nem recomendação", html)
        self.assertIn("Cobertura desta fotografia", html)
        self.assertIn("22/52 reconstruções restritas", html)
        self.assertIn("26 alertas na amostra ampla", html)
        self.assertIn("Não documentada na auditoria de 17/12/2026", html)
        self.assertEqual(html.count("<tr"), 17)  # 1 header + 16 combinations
        self.assertIn("Atual: GEX negativo", html)
        self.assertIn("<th>Leitura descritiva</th>", html)
        self.assertNotIn("<th>Estrutura Ideal</th>", html)

    def test_flip_unavailable_explains_iv_coverage_and_no_static_substitute(self):
        html = render_complete(gamma_flip=None)
        self.assertIn("Indisponível: cobertura de IV 78,0% (requer 100%)", html)
        self.assertIn("não preencher com o GEX estático", html)
        self.assertNotIn("Spot de inversão da curva GEX modelada", html)

    def test_available_flip_shows_model_zero_and_iv_coverage(self):
        html = render_complete(
            gamma_flip=159.4,
            per_strike=make_per_strike(gamma_model={"iv_coverage": 1.0, "flip": 159.4}),
        )
        self.assertIn("159,40", html)
        self.assertIn("Zero da curva GEX modelada", html)
        self.assertIn("cobertura de IV 100,0%", html)

    def test_partial_coverage_disables_scenario_and_shows_coverage(self):
        html = render_complete(
            total_gex=None,
            sig_gex="N/A", sig_dex="N/A", sig_vex="N/A", sig_tex="N/A",
            scenario_key=("N/A", "N/A", "N/A", "N/A"),
            per_strike=make_per_strike(
                coverage={"gamma": 0.5, "delta": 1.0, "vega": 0.75, "theta": 0.0},
                collection_warning={
                    "missing_expiries": ["23 dez W4"],
                    "empty_expiries": ["30 dez W5"],
                    "expired_expiries": [],
                },
            ),
        )
        self.assertIn("Diagnóstico indisponível", html)
        self.assertIn("50,0%", html)
        self.assertIn("75,0%", html)
        self.assertIn("0,0%", html)
        self.assertIn("Vencimentos sem OI válido: 30 dez W5", html)
        self.assertIn("Vencimentos ativos ausentes versus D-1: 23 dez W4", html)
        self.assertNotIn('class="active-row"', html)
        self.assertRegex(html, r'class="value mono [^"]+">N/A<')

    def test_responsive_markup_and_chart_fallback(self):
        html = render_complete()
        self.assertIn('name="viewport" content="width=device-width, initial-scale=1.0"', html)
        self.assertIn("overflow-x: auto", html)
        self.assertIn("min-width: 0", html)
        self.assertIn("minmax(0, 1fr)", html)
        self.assertIn("min-height: 44px", html)
        self.assertIn('class="table-scroll"', html)
        self.assertIn('class="chart-fallback"', html)
        self.assertIn("Resumo textual", html)
        self.assertIn("chart.js@4.4.0", html)
        self.assertIn("window.__chartFailed", html)
        self.assertIn("typeof Chart", html)
        self.assertIn("aria-label=", html)
        self.assertIn("role=\"img\"", html)
        self.assertIn("no-chart", html)
        self.assertIn("3 de 3 strikes com valor válido", html)

    def test_legacy_apis_remain_callable(self):
        self.assertEqual(
            diagnostic.determine_signals(1, 1, 5.01, 2.01),
            ("LONG", "POS", "ALTO", "ALTO"),
        )
        self.assertIn(diagnostic.determine_force("SHORT", "NEG", "ALTO", "ALTO"),
                      ("FORTE", "MODERADO", "LEVE"))
        self.assertTrue(callable(diagnostic.generate_strategy_suggestions))
        self.assertTrue(callable(diagnostic.suggest_buy_call))

    def test_main_generates_descriptive_page_without_automatic_suggestions(self):
        with tempfile.TemporaryDirectory() as folder:
            write_close_csv(folder)
            output = os.path.join(folder, "diagnostico.html")
            argv = [
                diagnostic.__name__, "--data-dir", folder, "--output", output,
                "--ref-date", "2026-12-16", "--ref-tag", "16dez",
                "--spot-d", "190", "--spot-d1", "189",
            ]
            with patch("sys.argv", argv), contextlib.redirect_stdout(io.StringIO()):
                code = diagnostic.main()
            self.assertEqual(code, 0)
            with open(output, encoding="utf-8") as fh:
                html = fh.read()
        self.assertIn("Cenário condicional observado", html)
        self.assertIn("Cobertura e ressalvas", html)
        self.assertNotIn("Sugestão de Strikes", html)
        self.assertNotIn("Estratégia", html)
        self.assertNotIn("Crash Iminente", html)
        self.assertNotIn('class="suggest-card"', html)


if __name__ == "__main__":
    unittest.main()
