import html
import math
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = str(ROOT / "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import bova11_forecast_views as views


def base_forecast(**overrides):
    data = {
        "date": "2026-12-16",
        "target_date": "2026-12-17",
        "spot": 161.05,
        "prev_spot": 160.30,
        "model": "Referência",
        "version": "1",
        "signal": "abstenção",
        "p_up": None,
        "lower": 158.67,
        "upper": 163.43,
        "reason": "Sem vantagem direcional validada. A faixa estima apenas o fechamento.",
        "source_hash": "abc123def456",
        "issued_at": "2026-12-17T13:26:00-03:00",
        "origin": "replay",
        "actual_close": None,
        "actual_return": None,
        "hit": None,
        "in_range": None,
        "oi_total": 205334261,
        "pcr_oi": 0.988,
        "gex": -31.06,
        "dex": -4.09,
        "iv_coverage": 0.78,
        "warnings": ["Aviso de teste"],
    }
    data.update(overrides)
    return data


def base_record(**overrides):
    data = {
        "date": "2026-12-15",
        "target_date": "2026-12-16",
        "spot": 160.30,
        "model": "Referência",
        "version": "1",
        "signal": "alta",
        "p_up": 0.56,
        "lower": 158.0,
        "upper": 163.0,
        "reason": "teste",
        "source_hash": "hash",
        "issued_at": "2026-12-15T20:00:00-03:00",
        "origin": "live",
        "actual_close": 161.05,
        "actual_return": 0.0047,
        "hit": True,
        "in_range": True,
        "gex": -50.0,
    }
    data.update(overrides)
    return data


def render(tmp, forecast=None, records=None):
    forecast = {} if forecast is None else forecast
    records = [] if records is None else records
    views.render_views(tmp, forecast, records)
    next_html = Path(tmp, "bova11_next.html").read_text(encoding="utf-8")
    score_html = Path(tmp, "bova11_scoreboard.html").read_text(encoding="utf-8")
    return next_html, score_html


def score_rows(score_html, period="all"):
    pattern = re.compile(
        r'<tr\b[^>]*data-period="' + re.escape(period) + r'"[^>]*>.*?</tr>',
        re.S,
    )
    rows = []
    for raw in pattern.findall(score_html):
        attrs_match = re.match(r"<tr\b([^>]*)>", raw, re.S)
        attrs_text = attrs_match.group(1) if attrs_match else ""
        attrs = dict(re.findall(r'([a-zA-Z0-9_-]+)="([^"]*)"', attrs_text))
        attrs = {key: html.unescape(value) for key, value in attrs.items()}
        metrics = {
            key: html.unescape(value)
            for key, value in re.findall(
                r'data-metric="([^"]+)"[^>]*>(.*?)</td>', raw, re.S
            )
        }
        text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
        rows.append({"attrs": attrs, "metrics": metrics, "text": text})
    return rows


class ForecastViewsContractTests(unittest.TestCase):
    def test_render_views_writes_two_pages_with_contract_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = views.render_views(
                tmp, base_forecast(), [base_record(origin="replay")]
            )
            self.assertEqual(set(paths), {"next", "scoreboard"})
            for path in paths.values():
                self.assertTrue(Path(path).is_file())
            next_html = Path(tmp, "bova11_next.html").read_text(encoding="utf-8")
            score_html = Path(tmp, "bova11_scoreboard.html").read_text(encoding="utf-8")

        self.assertIn("Próximo pregão", next_html)
        self.assertIn("Placar de previsões", score_html)
        self.assertIn('<html lang="pt-BR">', next_html)
        self.assertIn('<html lang="pt-BR">', score_html)

        # Datas em pt-BR e metadado ISO de referência.
        self.assertIn('<meta name="bova11-ref-date" content="2026-12-16">', next_html)
        self.assertIn("16/12/2026", next_html)
        self.assertIn("17/12/2026", next_html)
        self.assertIn('datetime="2026-12-17T13:26:00-03:00"', next_html)

        # Valores e rótulos do contrato, incluindo extras e avisos.
        for expected in [
            "161,05", "160,30", "+0,47%", "Referência", "Abstenção",
            "R$ 158,67 a R$ 163,43", "Reconstrução retrospectiva",
            "abc123def456", "205.334.261",
            "0,988", "-31,06", "-4,09", "78,0%", "Aviso de teste",
        ]:
            self.assertIn(expected, next_html)
        self.assertIn("Reconstrução retrospectiva", score_html)
        self.assertIn("Reconstrução", next_html)
        # Avisos de reconstrução e ausência de indicação operacional.
        self.assertIn("não é previsão publicada antes da abertura", next_html)
        self.assertIn("sem indicação operacional", next_html)
        for forbidden in ("comprar", "vender", "compra", "venda"):
            self.assertNotIn(forbidden, next_html.lower())
            self.assertNotIn(forbidden, score_html.lower())

    def test_missing_and_invalid_inputs_are_handled_without_none_or_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            forecast = {
                "date": "2026-12-17",
                "target_date": "2026-12-16",  # não posterior à data-base
                "spot": float("nan"),
                "model": "",
                "signal": "lado incerto",
                "p_up": math.inf,
                "lower": 164.0,
                "upper": 158.0,
                "iv_coverage": 2.0,
                "origin": "estranha",
                "warnings": "aviso textual",
            }
            records = [
                "não é dicionário",
                {},
                base_record(date=None, target_date=None, origin=None, gex=None),
            ]
            next_html, score_html = render(tmp, forecast, records)

        self.assertNotIn("None", next_html)
        self.assertNotIn("None", score_html)
        self.assertIn('<meta name="bova11-ref-date" content="2026-12-17">', next_html)
        self.assertIn("Não informado", next_html)
        self.assertIn("Realização pendente", next_html)
        self.assertIn("Cenários condicionais indisponíveis", next_html)
        self.assertIn("Avisos informados no registro", next_html)
        self.assertIn("aviso textual", next_html)
        self.assertIn("Campos ausentes na entrada", next_html)
        self.assertIn("Verificações automáticas da página", next_html)
        self.assertIn("data-alvo não é posterior", next_html.lower())
        self.assertIn("Origem não reconhecida", next_html)
        self.assertIn("não eram dicionários", score_html)
        self.assertIn("Regime não informado", score_html)

    def test_empty_forecast_and_records_render_empty_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            next_html, score_html = render(tmp, {"date": "17/12/2026"}, [])
        self.assertIn("Campos ausentes na entrada", next_html)
        self.assertNotIn("None", next_html)
        self.assertNotIn('<meta name="bova11-ref-date"', next_html)
        self.assertIn("17/12/2026", next_html)
        self.assertIn("Nenhum registro disponível para o placar", score_html)
        self.assertNotIn('data-period="all"', score_html)
        self.assertNotIn("None", score_html)

    def test_html_escaping_blocks_script_and_markup_injection(self):
        forecast = base_forecast(
            reason="</script><script>alert(1)</script>",
            source_hash='"><img src=x onerror=alert(1)>',
            warnings=["<b>aviso</b>"],
            model="<i>Modelo</i>",
        )
        records = [
            base_record(model="<b>M</b>", version="<script>x</script>", regime="<em>R</em>")
        ]
        with tempfile.TemporaryDirectory() as tmp:
            next_html, score_html = render(tmp, forecast, records)
        self.assertNotIn("<script>alert(1)</script>", next_html)
        self.assertNotIn("<img src=x onerror", next_html)
        self.assertNotIn("<b>aviso</b>", next_html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", next_html)
        self.assertIn("&lt;b&gt;aviso&lt;/b&gt;", next_html)
        self.assertNotIn("<b>M</b>", score_html)
        self.assertNotIn("<script>x</script>", score_html)
        self.assertIn("&lt;b&gt;M&lt;/b&gt;", score_html)

    def test_theme_toggle_accessibility_and_mobile_constraints(self):
        with tempfile.TemporaryDirectory() as tmp:
            next_html, score_html = render(tmp, base_forecast(), [base_record()])
        for page in (next_html, score_html):
            self.assertIn('name="viewport"', page)
            self.assertIn('id="theme-toggle"', page)
            self.assertIn('onclick="toggleTheme()"', page)
            self.assertIn("bova11-theme", page)
            self.assertIn("localStorage.getItem('bova11-theme')", page)
            self.assertIn("localStorage.setItem('bova11-theme'", page)
            self.assertIn('[data-theme="dark"]', page)
            self.assertIn("@media (max-width: 600px)", page)
            self.assertIn("overflow-x: auto", page)
            self.assertIn("prefers-reduced-motion", page)
            self.assertIn('class="skip-link"', page)
            self.assertIn('href="#conteudo"', page)
            self.assertNotIn("cdn.jsdelivr.net", page)
            self.assertNotIn("<script src=", page)
        self.assertIn('role="group"', score_html)
        self.assertIn('aria-live="polite"', score_html)
        self.assertIn('aria-pressed="true"', score_html)
        self.assertIn("<caption>", score_html)
        self.assertIn('scope="col"', score_html)

    def test_conditional_scenarios_and_actual_outcome_marking(self):
        forecast = base_forecast(
            signal="queda",
            p_up=0.41,
            actual_close=157.90,
            actual_return=(157.90 / 161.05 - 1),
            hit=False,
            in_range=False,
        )
        with tempfile.TemporaryDirectory() as tmp:
            next_html, score_html = render(tmp, forecast, [])
        self.assertIn('data-scenario="below"', next_html)
        self.assertIn('class="scenario observed" data-scenario="below"', next_html)
        self.assertNotIn('class="scenario observed" data-scenario="inside"', next_html)
        self.assertIn("Erro direcional", next_html)
        self.assertIn("Fora da faixa", next_html)
        self.assertIn("Retorno realizado", next_html)
        self.assertNotIn("Realização pendente:", next_html)
        self.assertIn("Unidades de GEX e DEX", next_html)
        self.assertIn("Nenhum registro disponível para o placar", score_html)

    def test_absent_realization_shows_pending_not_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            next_html, _ = render(tmp, base_forecast(), [])
        self.assertIn("Realização pendente", next_html)
        self.assertIn("Não avaliado ou pendente", next_html)
        self.assertIn("Não avaliada ou pendente", next_html)
        self.assertNotIn("Nenhum erro registrado", next_html)

    def test_origin_and_signal_labels_cover_live_late_replay_and_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            for origin, label in [
                ("live", "Emissão ao vivo"),
                ("pre_close", "Emissão antes do fechamento"),
                ("late", "Emissão atrasada"),
                ("replay", "Reconstrução retrospectiva"),
                ("outra", "Origem não reconhecida"),
            ]:
                next_html, score_html = render(
                    tmp,
                    base_forecast(origin=origin),
                    [base_record(origin=origin, signal="queda", hit=False)],
                )
                self.assertIn(label, next_html)
                self.assertIn(label, score_html)
            next_html, _ = render(tmp, base_forecast(signal="abstenção"), [])
            self.assertIn("Abstenção", next_html)
            self.assertIn("Sem direção afirmada", next_html)
            next_html, _ = render(tmp, base_forecast(signal="alta", p_up=0.62), [])
            self.assertIn("Alta", next_html)
            self.assertIn("62,0%", next_html)


class ScoreboardMetricTests(unittest.TestCase):
    def test_origins_versions_and_regimes_are_never_mixed(self):
        records = [
            base_record(origin="live", version="1", gex=-10, hit=True, signal="alta"),
            base_record(origin="live", version="1", gex=-10, hit=False, signal="queda"),
            base_record(origin="replay", version="1", gex=-10, hit=False, signal="queda"),
            base_record(origin="live", version="2", gex=-10, hit=True, signal="alta"),
            base_record(origin="live", version="1", gex=10, hit=True, signal="alta"),
            base_record(origin="live", version="1", gex=10, hit=False, signal="alta"),
            base_record(origin="live", version="1", gex=-10, regime="vol_alta", hit=True),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _, score_html = render(tmp, base_forecast(), records)

        rows = score_rows(score_html, "all")
        groups = {}
        for row in rows:
            key = (
                row["attrs"].get("data-origin"),
                row["attrs"].get("data-version"),
                row["attrs"].get("data-regime"),
            )
            groups[key] = row

        self.assertIn(("live", "1", "GEX negativo"), groups)
        self.assertIn(("replay", "1", "GEX negativo"), groups)
        self.assertIn(("live", "2", "GEX negativo"), groups)
        self.assertIn(("live", "1", "GEX positivo"), groups)
        self.assertIn(("live", "1", "vol_alta"), groups)

        # Cada origem/versão/regime tem sua própria contagem, sem somar grupos.
        self.assertEqual(groups[("live", "1", "GEX negativo")]["metrics"]["resolved"], "2")
        self.assertEqual(groups[("replay", "1", "GEX negativo")]["metrics"]["resolved"], "1")
        self.assertEqual(groups[("live", "2", "GEX negativo")]["metrics"]["resolved"], "1")
        self.assertEqual(groups[("live", "1", "GEX positivo")]["metrics"]["resolved"], "2")
        self.assertEqual(groups[("live", "1", "vol_alta")]["metrics"]["resolved"], "1")
        # Regime explícito não é somado ao GEX do mesmo registro.
        self.assertIn("GEX negativo", groups[("live", "1", "GEX negativo")]["text"])
        self.assertIn("Reconstrução retrospectiva", groups[("replay", "1", "GEX negativo")]["text"])
        self.assertIn("Emissão ao vivo", groups[("live", "1", "GEX negativo")]["text"])

    def test_windows_20_60_and_all_with_sample_sizes_and_pending(self):
        records = []
        for index in range(65):
            hit = index >= 5  # 5 erros iniciais e 60 acertos finais
            day = f"2026-{1 + index // 28:02d}-{1 + index % 28:02d}"
            records.append(
                base_record(
                    date=day,
                    target_date=day,
                    signal="alta",
                    p_up=0.6,
                    hit=hit,
                    in_range=True,
                    actual_return=0.01 if hit else -0.01,
                    gex=12.0,
                )
            )
        records.append(
            base_record(
                date="2026-12-20",
                target_date="2026-12-21",
                signal="alta",
                hit=None,
                in_range=None,
                actual_close=None,
                actual_return=None,
                gex=12.0,
            )
        )
        with tempfile.TemporaryDirectory() as tmp:
            _, score_html = render(tmp, base_forecast(), records)

        for period in ("20", "60", "all"):
            self.assertIn(f'data-period-btn="{period}"', score_html)
        by_period = {
            period: score_rows(score_html, period)[0] for period in ("20", "60", "all")
        }
        self.assertEqual(by_period["20"]["metrics"]["resolved"], "20")
        self.assertEqual(by_period["60"]["metrics"]["resolved"], "60")
        self.assertEqual(by_period["all"]["metrics"]["resolved"], "65")
        self.assertEqual(by_period["20"]["metrics"]["direction_accuracy"], "20/20 (100,0%)")
        self.assertEqual(by_period["60"]["metrics"]["direction_accuracy"], "60/60 (100,0%)")
        self.assertEqual(by_period["all"]["metrics"]["direction_accuracy"], "60/65 (92,3%)")
        for period in ("20", "60", "all"):
            self.assertEqual(by_period[period]["metrics"]["pending"], "1")
        # Sem JS, apenas a janela "Todos" começa visível.
        self.assertIn('data-period="20"', score_html)
        self.assertIn('data-period="60"', score_html)
        self.assertRegex(score_html, r'data-period="20"[^>]*hidden')
        self.assertRegex(score_html, r'data-period="60"[^>]*hidden')
        for row in score_rows(score_html, "all"):
            self.assertNotIn("hidden", row["attrs"])

    def test_abstentions_stay_in_coverage_denominator_and_pending_excluded(self):
        records = [
            base_record(signal="alta", hit=True, in_range=True, actual_return=0.01),
            base_record(
                date="2026-12-13",
                target_date="2026-12-14",
                signal="abstenção",
                p_up=None,
                hit=None,
                in_range=True,
                actual_return=0.01,
            ),
            base_record(
                date="2026-12-12",
                target_date="2026-12-13",
                signal="queda",
                p_up=0.4,
                hit=None,
                in_range=None,
                actual_close=160.0,
                actual_return=0.0,
            ),
            base_record(
                date="2026-12-16",
                target_date="2026-12-17",
                signal="alta",
                hit=None,
                in_range=None,
                actual_close=None,
                actual_return=None,
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _, score_html = render(tmp, base_forecast(), records)
        row = score_rows(score_html, "all")[0]
        self.assertEqual(row["metrics"]["resolved"], "3")
        self.assertEqual(row["metrics"]["pending"], "1")
        self.assertEqual(row["metrics"]["abstentions"], "1")
        self.assertEqual(row["metrics"]["signal_coverage"], "2/3 (66,7%)")
        self.assertEqual(row["metrics"]["direction_accuracy"], "1/1 (100,0%)")
        self.assertEqual(row["metrics"]["range_inside"], "2/2 (100,0%)")
        self.assertEqual(row["metrics"]["range_coverage"], "2/3 (66,7%)")

    def test_errors_by_side_range_and_last_error_have_denominators_and_dates(self):
        records = [
            base_record(
                date="2026-12-10",
                target_date="2026-12-11",
                signal="alta",
                hit=False,
                in_range=True,
                actual_return=-0.01,
            ),
            base_record(
                date="2026-12-11",
                target_date="2026-12-12",
                signal="alta",
                hit=True,
                in_range=False,
                actual_return=0.02,
            ),
            base_record(
                date="2026-12-12",
                target_date="2026-12-13",
                signal="queda",
                p_up=0.35,
                hit=False,
                in_range=False,
                actual_return=0.03,
            ),
            base_record(
                date="2026-12-13",
                target_date="2026-12-14",
                signal="queda",
                p_up=0.35,
                hit=True,
                in_range=True,
                actual_return=-0.02,
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _, score_html = render(tmp, base_forecast(), records)
        row = score_rows(score_html, "all")[0]
        self.assertEqual(row["metrics"]["correct_up"], "1/2 (50,0%)")
        self.assertEqual(row["metrics"]["errors_up"], "1/2 (50,0%)")
        self.assertEqual(row["metrics"]["correct_down"], "1/2 (50,0%)")
        self.assertEqual(row["metrics"]["errors_down"], "1/2 (50,0%)")
        self.assertEqual(row["metrics"]["range_inside"], "2/4 (50,0%)")
        self.assertEqual(row["metrics"]["range_coverage"], "4/4 (100,0%)")
        self.assertEqual(row["metrics"]["mae_pp"], "2,00")
        # Erro mais recente: 12/12 -> 13/12, com queda prevista e retorno positivo.
        self.assertIn("12/12/2026 → 13/12/2026", row["text"])
        self.assertIn("erro de direção e faixa", row["text"])
        self.assertIn("sinal queda", row["text"])
        self.assertIn("+3,00%", row["text"])
        self.assertIn("fora da faixa", row["text"])

    def test_nested_extras_gex_and_explicit_regime(self):
        records = [
            base_record(gex=None, extras={"features": {"gex": -5}}),
            base_record(
                date="2026-12-14",
                target_date="2026-12-15",
                gex=None,
                extras={"regime": "juros"},
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _, score_html = render(tmp, base_forecast(), records)
        regimes = {row["attrs"].get("data-regime") for row in score_rows(score_html)}
        self.assertEqual(regimes, {"GEX negativo", "juros"})

    def test_filter_controls_include_actual_values_and_duplicate_note(self):
        records = [
            base_record(date="2026-12-15", target_date="2026-12-16", model="Modelo A"),
            base_record(date="2026-12-15", target_date="2026-12-16", model="Modelo A"),
            base_record(
                date="2026-12-16",
                target_date="2026-12-16",
                model="Modelo B",
                version="2",
                origin="late",
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _, score_html = render(tmp, base_forecast(), records)
        self.assertIn('<option value="Modelo A">Modelo A</option>', score_html)
        self.assertIn('<option value="Modelo B">Modelo B</option>', score_html)
        self.assertIn('<option value="2">2</option>', score_html)
        self.assertIn('<option value="late">', score_html)
        self.assertIn("repetem a mesma combinação", score_html)
        self.assertIn("data-alvo não posterior à data-base", score_html)
        # Todos os registros permanecem contabilizados.
        rows = score_rows(score_html)
        resolved_total = sum(int(row["metrics"]["resolved"]) for row in rows)
        self.assertEqual(resolved_total, 3)

    def test_scoreboard_does_not_embed_hardcoded_or_causal_claims(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, score_html = render(tmp, base_forecast(), [base_record(gex=5)])
        self.assertIn("não estabelecem causalidade", score_html)
        self.assertIn("não são somadas", score_html)
        # Nenhum valor de exemplo fixo do módulo aparece sem entrada correspondente.
        self.assertNotIn("205.334.261", score_html)
        self.assertNotIn("161,05", score_html)


if __name__ == "__main__":
    unittest.main()
