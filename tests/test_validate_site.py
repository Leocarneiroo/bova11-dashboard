import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
for path in (ROOT, SCRIPTS):
    if path not in sys.path:
        sys.path.insert(0, path)

import bova11_validate_site as validator


BASE_MODULES = [
    "bova11_rankings_pro_15dez_vs_16dez.html",
    "bova11_gex_pro_15dez_vs_16dez.html",
    "bova11_insights_15Dez_vs_16Dez.html",
    "bova11_trade_score_15dez_vs_16dez.html",
    "bova11_oi_stats_light.html",
    "bova11_tex_dex_vex_15dez_vs_16dez.html",
    "bova11_max_pain.html",
    "bova11_gravity_map.html",
    "bova11_market_gamma.html",
    "bova11_skew_history.html",
    "bova11_quant_institucional.html",
    "bova11_diagnostico_4d.html",
    "bova11_chain_oi_changes.html",
]
MODULES = BASE_MODULES + ["bova11_next.html", "bova11_scoreboard.html"]


def write_site(root, *, ref_date="2026-12-16", modules=None, date_meta=True, create_files=True):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    modules = list(MODULES if modules is None else modules)
    module_entries = [
        {"title": f"Módulo {index}", "file": name, "group": "Hoje", "priority": index}
        for index, name in enumerate(modules, start=1)
    ]
    meta = f'<meta name="bova11-ref-date" content="{ref_date}">' if date_meta else ""
    index_html = f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="UTF-8">{meta}<title>Dashboard</title>
<script src="shared.js"></script></head>
<body><iframe src="{modules[0] if modules else ''}"></iframe>
<script>const MODULES = {json.dumps(module_entries, ensure_ascii=False)};</script>
</body></html>"""
    (root / "index.html").write_text(index_html, encoding="utf-8")
    (root / "shared.js").write_text("// shared\n", encoding="utf-8")
    if create_files:
        for name in modules:
            if ".." in Path(name).parts or name.startswith("/") or "\\" in name:
                continue
            (root / name).write_text(
                f"""<!DOCTYPE html><html lang="pt-BR"><head><meta charset="UTF-8">{meta}
<script src="shared.js"></script></head><body>{name}</body></html>""",
                encoding="utf-8",
            )
    return root


class ValidateSiteTests(unittest.TestCase):
    def test_valid_site_with_date_metadata_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = write_site(tmp)
            result = validator.validate_site(site, "2026-12-16")

        self.assertTrue(result.ok, result.errors)
        self.assertEqual(len(result.modules), 15)
        self.assertEqual(result.errors, [])
        self.assertIn("index.html", result.date_validated)
        self.assertEqual(len(result.date_validated), 16)
        self.assertEqual(result.date_unverified, [])

    def test_site_without_date_metadata_passes_but_reports_not_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = write_site(tmp, date_meta=False)
            result = validator.validate_site(site, "2026-12-16")

        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.date_validated, [])
        self.assertIn("index.html", result.date_unverified)
        self.assertIn("bova11_next.html", result.date_unverified)
        report = validator.format_report(result)
        self.assertIn("Data não verificada", report)
        self.assertIn("sem metadado explícito", report)

    def test_date_metadata_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = write_site(tmp, ref_date="2026-12-15")
            result = validator.validate_site(site, "2026-12-16")

        self.assertFalse(result.ok)
        self.assertTrue(any("divergente" in err for err in result.errors))

    def test_malformed_date_metadata_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = write_site(tmp, date_meta=False)
            page = site / "bova11_next.html"
            page.write_text(
                page.read_text(encoding="utf-8").replace(
                    "<body>",
                    '<body data-ref-date="16/12/2026">',
                ),
                encoding="utf-8",
            )
            result = validator.validate_site(site, "2026-12-16")

        self.assertFalse(result.ok)
        self.assertTrue(any("metadado de data" in err and "inválido" in err for err in result.errors))

    def test_wrong_module_count_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = write_site(tmp, modules=MODULES[:-1])
            result = validator.validate_site(site, "2026-12-16")

        self.assertFalse(result.ok)
        self.assertTrue(any("14" in err and "15" in err for err in result.errors))

    def test_required_next_and_scoreboard_modules_are_enforced(self):
        with tempfile.TemporaryDirectory() as tmp:
            modules = [name for name in MODULES if name != "bova11_next.html"]
            modules.append("bova11_extra.html")
            site = write_site(tmp, modules=modules)
            result = validator.validate_site(site, "2026-12-16")

        self.assertFalse(result.ok)
        self.assertTrue(any("bova11_next.html" in err for err in result.errors))

    def test_missing_listed_module_file_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = write_site(tmp)
            (site / "bova11_scoreboard.html").unlink()
            result = validator.validate_site(site, "2026-12-16")

        self.assertFalse(result.ok)
        self.assertTrue(any("bova11_scoreboard.html" in err and "não existe" in err for err in result.errors))

    def test_duplicate_module_entry_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            modules = list(MODULES)
            modules[-1] = modules[0]
            site = write_site(tmp, modules=modules)
            result = validator.validate_site(site, "2026-12-16")

        self.assertFalse(result.ok)
        self.assertTrue(any("repetido" in err for err in result.errors))

    def test_missing_index_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = validator.validate_site(tmp, "2026-12-16")

        self.assertFalse(result.ok)
        self.assertTrue(any("index.html" in err for err in result.errors))

    def test_missing_modules_constant_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = write_site(tmp)
            (site / "index.html").write_text(
                "<html><body>sem modulos</body></html>", encoding="utf-8"
            )
            result = validator.validate_site(site, "2026-12-16")

        self.assertFalse(result.ok)
        self.assertTrue(any("const MODULES" in err for err in result.errors))

    def test_missing_local_asset_fails_and_external_asset_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = write_site(tmp)
            (site / "shared.js").unlink()
            index = site / "index.html"
            index.write_text(
                index.read_text(encoding="utf-8").replace(
                    "</head>",
                    '<script src="https://example.com/lib.js"></script></head>',
                ),
                encoding="utf-8",
            )
            result = validator.validate_site(site, "2026-12-16")

        self.assertFalse(result.ok)
        self.assertTrue(any("shared.js" in err and "ausente" in err for err in result.errors))
        self.assertFalse(any("example.com" in err for err in result.errors))

    def test_unsafe_module_path_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            modules = list(MODULES)
            modules[0] = "../fora.html"
            site = write_site(tmp, modules=modules)
            result = validator.validate_site(site, "2026-12-16")

        self.assertFalse(result.ok)
        self.assertTrue(any("inseguro" in err or "não permitido" in err for err in result.errors))

    def test_cli_exit_codes_and_report(self):
        script = os.path.join(SCRIPTS, "bova11_validate_site.py")
        with tempfile.TemporaryDirectory() as tmp:
            site = write_site(tmp)
            ok = subprocess.run(
                [sys.executable, script, "--output", str(site), "--ref-date", "2026-12-16"],
                text=True,
                capture_output=True,
            )
            bad = subprocess.run(
                [sys.executable, script, "--output", str(site), "--ref-date", "2026-12-17"],
                text=True,
                capture_output=True,
            )
            invalid_date = subprocess.run(
                [sys.executable, script, "--output", str(site), "--ref-date", "16/12/2026"],
                text=True,
                capture_output=True,
            )

        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("RESULTADO: estrutura local válida", ok.stdout)
        self.assertIn("Data conferida por metadado explícito", ok.stdout)
        self.assertEqual(bad.returncode, 1)
        self.assertIn("FALHA", bad.stdout)
        self.assertEqual(invalid_date.returncode, 2)


if __name__ == "__main__":
    unittest.main()
