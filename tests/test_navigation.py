import inspect
import json
import os
import re
import sys
import tempfile
import unittest


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import bova11_navigation as nav


EXPECTED_DESTINATIONS = [
    "Hoje",
    "Próximo pregão",
    "Posições",
    "Exposições",
    "Volatilidade",
    "Placar",
]

BASE_FILES = {
    "bova11_rankings_pro_27mai_vs_28mai.html",
    "bova11_gex_pro_27mai_vs_28mai.html",
    "bova11_insights_27Mai_vs_28Mai.html",
    "bova11_trade_score_27mai_vs_28mai.html",
    "bova11_oi_stats_light.html",
    "bova11_tex_dex_vex_27mai_vs_28mai.html",
    "bova11_max_pain.html",
    "bova11_gravity_map.html",
    "bova11_market_gamma.html",
    "bova11_skew_history.html",
    "bova11_quant_institucional.html",
    "bova11_diagnostico_4d.html",
    "bova11_chain_oi_changes.html",
    "bova11_next.html",
    "bova11_scoreboard.html",
}


def parse_modules_snapshot(html):
    match = re.search(r"const MODULES = (\[.*?\]);", html, re.S)
    if not match:
        raise AssertionError("const MODULES = ... não encontrado no HTML")
    return json.loads(match.group(1))


class DashboardModulesTests(unittest.TestCase):
    def setUp(self):
        self.modules = nav.build_dashboard_modules("27mai", "28mai", "27/Mai", "28/Mai")

    def test_returns_15_modules_with_runner_compatible_keys(self):
        self.assertEqual(len(self.modules), 15)
        self.assertEqual({module["file"] for module in self.modules}, BASE_FILES)
        for module in self.modules:
            self.assertEqual(
                set(module.keys()),
                {"title", "file", "group", "priority", "description", "quick"},
            )
            self.assertTrue(module["title"])
            self.assertTrue(module["description"])
            self.assertIn(module["group"], EXPECTED_DESTINATIONS)
            self.assertIsInstance(module["priority"], int)
            self.assertIsInstance(module["quick"], bool)
            self.assertTrue(module["file"].endswith(".html"))
        self.assertEqual(
            sorted({module["group"] for module in self.modules}),
            sorted(EXPECTED_DESTINATIONS),
        )

    def test_dynamic_filenames_follow_existing_runner_patterns(self):
        by_title = {module["title"]: module for module in self.modules}
        self.assertEqual(
            by_title["Rankings & Overview"]["file"],
            "bova11_rankings_pro_27mai_vs_28mai.html",
        )
        self.assertEqual(
            by_title["Insights Analíticos"]["file"],
            "bova11_insights_27Mai_vs_28Mai.html",
        )
        self.assertEqual(
            by_title["Trade Score & Bias"]["file"],
            "bova11_trade_score_27mai_vs_28mai.html",
        )
        self.assertEqual(
            by_title["GEX & MaxPain"]["file"],
            "bova11_gex_pro_27mai_vs_28mai.html",
        )
        self.assertEqual(
            by_title["GEX DEX VEX TEX CEX"]["file"],
            "bova11_tex_dex_vex_27mai_vs_28mai.html",
        )

    def test_priorities_are_unique_inside_destination_and_sorted(self):
        for destination in EXPECTED_DESTINATIONS:
            group = [m for m in self.modules if m["group"] == destination]
            priorities = [m["priority"] for m in group]
            self.assertEqual(priorities, sorted(priorities))
            self.assertEqual(len(priorities), len(set(priorities)))
        self.assertEqual(self.modules[0]["file"], "bova11_rankings_pro_27mai_vs_28mai.html")


class IndexGenerationTests(unittest.TestCase):
    def test_signature_keeps_output_dir_keyword_only(self):
        signature = inspect.signature(nav.gerar_index_html)
        self.assertEqual(
            list(signature.parameters),
            [
                "tag_d1",
                "tag_d",
                "data_d1",
                "data_d",
                "update_label",
                "output_dir",
                "ref_date",
                "spot",
                "unavailable",
            ],
        )
        self.assertEqual(signature.parameters["output_dir"].kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertEqual(signature.parameters["ref_date"].default, None)
        self.assertEqual(signature.parameters["spot"].default, None)
        self.assertEqual(signature.parameters["unavailable"].default, ())

    def test_writes_index_in_output_dir_and_returns_path(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = nav.gerar_index_html(
                "27mai",
                "28mai",
                "27/Mai",
                "28/Mai",
                "28/05/2026 10:00",
                output_dir=tmpdir,
                ref_date="2026-05-28",
                spot=161.05,
            )
            self.assertIsInstance(path, str)
            self.assertEqual(os.path.dirname(path), tmpdir)
            self.assertEqual(os.path.basename(path), "index.html")
            self.assertTrue(os.path.isfile(path))
            with open(path, encoding="utf-8") as handle:
                html = handle.read()

        self.assertIn("const MODULES = ", html)
        embedded = parse_modules_snapshot(html)
        self.assertEqual(embedded, nav.build_dashboard_modules("27mai", "28mai", "27/Mai", "28/Mai"))
        self.assertIn("const MODULE_MAP = ", html)
        self.assertIn("const DASHBOARD_VERSION = ", html)

    def test_six_destinations_shortcuts_details_and_mobile_more(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = nav.gerar_index_html(
                "27mai", "28mai", "27/Mai", "28/Mai", "teste", output_dir=tmpdir
            )
            with open(path, encoding="utf-8") as handle:
                html = handle.read()

        for destination in EXPECTED_DESTINATIONS:
            self.assertIn(destination, html)
        self.assertIn('class="shortcut-grid"', html)
        self.assertIn('class="nav-details"', html)
        self.assertIn(">Atalhos<", html)
        self.assertIn(">Detalhes<", html)
        for detail_file in BASE_FILES:
            self.assertIn('data-file="{}"'.format(detail_file), html)

        bottom_nav = html.split('<nav class="bottom-nav"', 1)[1].split("</nav>", 1)[0]
        for label in ("Hoje", "Próximo", "Posições", "Placar", "Mais"):
            self.assertIn(">{}<".format(label), bottom_nav)
        self.assertIn('id="bottom-more"', bottom_nav)
        self.assertIn('aria-controls="sidebar"', bottom_nav)
        self.assertIn('aria-expanded="false"', html)
        # "Mais" abre a navegação lateral, que contém os dois destinos extras.
        sidebar = html.split('<nav class="sidebar"', 1)[1].split("</nav>", 1)[0]
        self.assertIn("Exposições", sidebar)
        self.assertIn("Volatilidade", sidebar)

    def test_header_single_base_date_spot_and_update_label(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = nav.gerar_index_html(
                "15dez",
                "16dez",
                "15/Dez",
                "16/Dez",
                "17/12/2026 13:26:00",
                output_dir=tmpdir,
                ref_date="2026-12-16",
                spot=161.05,
            )
            with open(path, encoding="utf-8") as handle:
                html = handle.read()

        self.assertEqual(html.count("<header"), 1)
        self.assertEqual(html.count('id="theme-toggle"'), 1)
        self.assertEqual(html.count("Atualizado"), 1)
        self.assertIn("<dt>Data-base</dt>", html)
        self.assertIn('<time datetime="2026-12-16">16/12/2026</time>', html)
        self.assertIn("Comparação 15/Dez → 16/Dez", html)
        self.assertIn("<dt>Spot</dt>", html)
        self.assertIn("R$ 161,05", html)
        self.assertIn('data-value="161.05"', html)
        self.assertIn("15 de 15 módulos", html)
        self.assertIn("17/12/2026 13:26:00", html)

    def test_theme_is_single_persistent_and_synced_with_iframe(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = nav.gerar_index_html(
                "27mai", "28mai", "27/Mai", "28/Mai", "teste", output_dir=tmpdir
            )
            with open(path, encoding="utf-8") as handle:
                html = handle.read()

        self.assertIn("function checkIframe()", html)
        self.assertIn("function syncThemeToIframe()", html)
        self.assertIn("if (!current) return;", html)
        self.assertIn("iframe.removeAttribute('data-module-file')", html)
        between = html.split("function checkIframe()", 1)[1].split(
            "function refreshCurrentFrame()", 1
        )[0]
        self.assertIn("syncThemeToIframe();", between)
        self.assertIn("localStorage.getItem('bova11-theme')", html)
        self.assertIn("localStorage.setItem('bova11-theme'", html)
        self.assertIn("type: 'bova11-theme'", html)
        self.assertIn("postMessage", html)
        self.assertIn("hideEmbeddedChrome(doc)", html)
        self.assertIn(".theme-toggle { display: none !important; }", html)
        self.assertIn(".page-header { display: none !important; }", html)
        self.assertIn("addEventListener('storage'", html)

    def test_unavailable_skips_initial_file_and_marks_nav(self):
        modules = nav.build_dashboard_modules("27mai", "28mai", "27/Mai", "28/Mai")
        blocked = modules[0]["file"]
        with tempfile.TemporaryDirectory() as tmpdir:
            path = nav.gerar_index_html(
                "27mai",
                "28mai",
                "27/Mai",
                "28/Mai",
                "teste",
                output_dir=tmpdir,
                unavailable=[blocked, "output/arquivo_ignorado.html"],
            )
            with open(path, encoding="utf-8") as handle:
                html = handle.read()

        iframe_tag = re.search(r"<iframe[^>]+>", html).group(0)
        self.assertNotIn(blocked, iframe_tag)
        self.assertIn('src="{}?v='.format(modules[1]["file"]), iframe_tag)
        self.assertIn('data-file="{}"'.format(blocked), html)
        self.assertRegex(
            html,
            r'class="module-link[^"]*is-unavailable"[^>]*data-file="{}"'.format(re.escape(blocked))
            + '|data-file="{}"[^>]*class="module-link[^"]*is-unavailable"'.format(re.escape(blocked))
            + '|data-file="{}"[^>]*aria-disabled="true"'.format(re.escape(blocked)),
        )
        self.assertIn("14 de 15 módulos", html)
        self.assertIn("const UNAVAILABLE = ", html)
        self.assertIn(blocked, html.split("const UNAVAILABLE = ", 1)[1].split(";", 1)[0])
        self.assertIn("function showFallback(", html)
        self.assertIn('id="fallback"', html)

    def test_unavailable_all_modules_renders_fallback_without_broken_src(self):
        modules = nav.build_dashboard_modules("27mai", "28mai", "27/Mai", "28/Mai")
        with tempfile.TemporaryDirectory() as tmpdir:
            path = nav.gerar_index_html(
                "27mai",
                "28mai",
                "27/Mai",
                "28/Mai",
                "teste",
                output_dir=tmpdir,
                unavailable={module["file"] for module in modules},
            )
            with open(path, encoding="utf-8") as handle:
                html = handle.read()

        iframe_tag = re.search(r"<iframe[^>]+>", html).group(0)
        self.assertNotIn("src=", iframe_tag)
        self.assertIn(" hidden", iframe_tag)
        self.assertIn("0 de 15 módulos", html)
        self.assertIn("Nenhum módulo disponível", html)
        fallback_tag = re.search(r'<div class="fallback"[^>]*>', html).group(0)
        self.assertNotIn(" hidden", fallback_tag)

    def test_unavailable_accepts_single_string_and_none(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = nav.gerar_index_html(
                "27mai",
                "28mai",
                "27/Mai",
                "28/Mai",
                "teste",
                output_dir=tmpdir,
                unavailable="bova11_rankings_pro_27mai_vs_28mai.html",
            )
            with open(path, encoding="utf-8") as handle:
                html = handle.read()
            self.assertIn("14 de 15 módulos", html)
            self.assertIn(
                'src="bova11_insights_27Mai_vs_28Mai.html?v=',
                html,
            )
        with tempfile.TemporaryDirectory() as tmpdir:
            path = nav.gerar_index_html(
                "27mai",
                "28mai",
                "27/Mai",
                "28/Mai",
                "teste",
                output_dir=tmpdir,
                unavailable=None,
            )
            with open(path, encoding="utf-8") as handle:
                html = handle.read()
            self.assertIn("15 de 15 módulos", html)

    def test_mobile_and_accessibility_contract(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = nav.gerar_index_html(
                "27mai", "28mai", "27/Mai", "28/Mai", "teste", output_dir=tmpdir,
                ref_date="2026-05-28", spot=161.05,
            )
            with open(path, encoding="utf-8") as handle:
                html = handle.read()

        self.assertIn('lang="pt-BR"', html)
        self.assertIn("viewport-fit=cover", html)
        self.assertIn("max-width: 899px", html)
        self.assertIn("max-width: 340px", html)
        self.assertIn("overflow-x: hidden", html)
        self.assertIn("minmax(0, 1fr)", html)
        self.assertIn("min-height: 44px", html)
        self.assertIn("min-height: 48px", html)
        self.assertIn(":focus-visible", html)
        self.assertIn("prefers-reduced-motion", html)
        self.assertIn('class="skip-link"', html)
        self.assertIn('href="#main-content"', html)
        self.assertIn('aria-label="Destinos e detalhes dos módulos"', html)
        self.assertIn('aria-label="Navegação rápida"', html)
        self.assertIn('role="alert"', html)
        self.assertIn('aria-live="assertive"', html)
        self.assertIn('aria-current="page"', html)
        self.assertIn("aria-label=\"Alternar para tema escuro\"", html)
        self.assertIn("aria-pressed=\"false\"", html)
        self.assertIn("focus()", html)
        self.assertIn("event.key === 'Escape'", html)

    def test_missing_ref_date_and_spot_are_explicit_without_inventing_values(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = nav.gerar_index_html(
                "27mai", "28mai", "27/Mai", "28/Mai", "teste", output_dir=tmpdir
            )
            with open(path, encoding="utf-8") as handle:
                html = handle.read()

        self.assertIn("Data-base", html)
        self.assertIn("27/Mai", html)
        self.assertIn("28/Mai", html)
        self.assertIn("não informado", html)
        self.assertNotIn("R$ ", html)

    def test_dynamic_text_is_escaped_in_header_and_script(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = nav.gerar_index_html(
                "27mai",
                "28mai",
                "27/Mai",
                "28/Mai",
                "10:00 </script><script>alert(1)</script> __NAV__",
                output_dir=tmpdir,
                ref_date="2026-05-28",
                spot="<b>161,05</b>",
            )
            with open(path, encoding="utf-8") as handle:
                html = handle.read()

        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn("<b>161,05</b>", html)
        self.assertIn("&lt;b&gt;161,05&lt;/b&gt;", html)
        self.assertIn("\\u003c/script>", html)
        # O texto dinâmico não é reinterpretado como token do template.
        self.assertIn("__NAV__", html)
        self.assertEqual(html.count('<nav class="sidebar"'), 1)
        self.assertIn('id="sidebar"', html)


if __name__ == "__main__":
    unittest.main()
