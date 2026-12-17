#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BOVA11 Runner — Orquestrador de todos os scripts
=================================================
Roda os módulos ativos na sequência correta.

Pede os dados de spot UMA única vez e repassa para todos os scripts.

Uso:
  python3 bova11_runner.py
"""

import os
import sys
import re
import math
import shutil
from pathlib import Path
import subprocess
import importlib.util

DIR         = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.join(DIR, 'scripts')
DATA_DIR    = os.path.join(DIR, 'data')
OUTPUT_DIR  = os.path.join(DIR, 'output')
HISTORY_DIR = os.path.join(DIR, 'history')
SPOT_HISTORY_FILE = os.path.join(HISTORY_DIR, 'bova11_spot_history.json')

if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from bova11_shared import discover_date_tags, normalize_tag, tag_to_iso_nearest, upsert_spot_history
from bova11_navigation import build_dashboard_modules, gerar_index_html as render_index
from bova11_prune_site import prune_site
from bova11_xlsx import load_options_snapshot

# ═══════════════════════════════════════
# LISTA DE SCRIPTS (em ordem de execução)
# ═══════════════════════════════════════
SCRIPTS = [
    ("1/12",  "bova11_auto.py",                "Dashboard Principal (OI, GEX, MaxPain)"),
    ("2/12",  "bova11_insights_auto.py",       "Insights Narrativos por Vencimento"),
    ("3/12",  "bova11_skew_history.py",        "Histórico de IV / Skew"),
    ("4/12",  "bova11_trade_score_james.py",   "Trade Score e liquidez"),
    ("5/12",  "bova11_quant_institucional.py", "Quant Institucional (RevL / MoM / Força Relativa)"),
    ("6/12",  "bova11_tex_dex_vex.py",         "GEX / DEX / VEX / TEX / CEX — Perfis por Spot"),
    ("7/12",  "bova11_oi_stats_light.py",      "OI Stats — Distribuição Estatística"),
    ("8/12",  "bova11_max_pain.py",            "Max Pain Relevance Indicator"),
    ("9/12",  "bova11_gravity.py",             "Mapa Gravitacional — μOI / μGEX / μDEX / Convergência"),
    ("10/12", "bova11_market_gamma.py",        "Market Gamma — Curva Líquida Agregada e por Vencimento"),
    ("11/12", "bova11_diagnostico_4d.py",      "Diagnóstico 4D — Cenário GEX/DEX/VEX/TEX"),
    ("12/12", "bova11_chain_oi_changes.py",    "Chain OI Changes — Variação de OI por Contrato"),
]

# ═══════════════════════════════════════
# AUTO-DISCOVERY DE DATAS (igual aos outros scripts)
# ═══════════════════════════════════════
def tag_to_iso_date(tag, reference_date=None):
    return tag_to_iso_nearest(tag, reference_date)

def find_missing_deps():
    required = {
        "numpy": [
            "bova11_oi_stats_light.py",
            "bova11_gravity.py",
            "bova11_quant_institucional.py",
        ],
        "pandas": [
            "bova11_oi_stats_light.py",
            "bova11_max_pain.py",
            "bova11_gravity.py",
            "bova11_quant_institucional.py",
        ],
        "scipy": [
            "bova11_oi_stats_light.py",
            "bova11_gravity.py",
        ],
        "yfinance": [
            "bova11_quant_institucional.py",
        ],
    }
    missing = {}
    for pkg, scripts in required.items():
        if importlib.util.find_spec(pkg) is None:
            missing[pkg] = scripts
    return missing

def format_date_label(tag):
    meses = {
        'jan': 'Jan', 'fev': 'Fev', 'mar': 'Mar', 'abr': 'Abr',
        'mai': 'Mai', 'jun': 'Jun', 'jul': 'Jul', 'ago': 'Ago',
        'set': 'Set', 'out': 'Out', 'nov': 'Nov', 'dez': 'Dez'
    }
    normalized = re.sub(r'(pos|pre)([a-z]{3})$', r'\2', tag.lower())
    m = re.match(r'(\d{1,2})([a-z]{3})$', normalized)
    if m:
        dia = m.group(1)
        mes = meses.get(m.group(2), m.group(2).capitalize())
        return f"{dia}/{mes}"
    return tag

def discover_dates():
    return discover_date_tags(DATA_DIR)

# ═══════════════════════════════════════
# INPUT DE SPOT
# ═══════════════════════════════════════
def ask_spot(prompt):
    while True:
        raw = input(f"  {prompt}: ").strip().replace(',', '.')
        try:
            val = float(raw)
            if math.isfinite(val) and val > 0:
                return val
            print("  ❌ O spot deve ser positivo.")
        except ValueError:
            print("  ❌ Valor inválido. Use formato: 188.50")

def ask_strike_range():
    """Para o skew_history: pede range de strikes (Enter = padrão)."""
    default_min, default_max = 140, 180
    print(f"\n  Range de strikes para o Skew History (padrão: {default_min} a {default_max})")
    try:
        min_str = input(f"    Strike mínimo [{default_min}]: ").strip()
        max_str = input(f"    Strike máximo [{default_max}]: ").strip()
        min_val = int(min_str) if min_str else default_min
        max_val = int(max_str) if max_str else default_max
        return min_val, max_val
    except Exception:
        print("  ⚠️ Entrada inválida, usando padrão.")
        return default_min, default_max

# ═══════════════════════════════════════
# EXECUÇÃO DE SCRIPT
# ═══════════════════════════════════════
def run_script(script_path, stdin_input, args=()):
    """Executa um script Python passando stdin_input como entrada."""
    result = subprocess.run(
        [sys.executable, script_path, *args],
        input=stdin_input,
        cwd=DIR,
        text=True,
        capture_output=False,  # mostra output diretamente no terminal
    )
    return result.returncode

def publish_output_dashboard(now_str=None):
    """Poda e publica o conteúdo de output/ na branch gh-pages."""
    if now_str is None:
        from datetime import datetime

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    removed = prune_site(OUTPUT_DIR)
    if removed:
        print(f"  🧹 {len(removed)} arquivo(s) antigos removidos do site.")

    subprocess.check_call(
        ["git", "add", "-A"],
        cwd=OUTPUT_DIR,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if subprocess.run(
        ["git", "diff", "--cached", "--quiet"],
        cwd=OUTPUT_DIR,
    ).returncode == 0:
        print("  ✓ Nada novo para publicar.")
        return

    subprocess.check_call(
        ["git", "commit", "-m", f"Auto-update: {now_str}"],
        cwd=OUTPUT_DIR,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.check_call(
        ["git", "push", "origin", "gh-pages"],
        cwd=OUTPUT_DIR,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

def finalize_dashboard_run(errors):
    """Mostra resumo final e oferece publicação, mesmo em atualização parcial."""
    print()
    print("=" * 65)
    if not errors:
        print(" ✅ TODOS OS SCRIPTS CONCLUÍDOS COM SUCESSO!")
        print()
        print(" 🌟 DASHBOARD UNIFICADO GERADO!")
        prompt = " 🌐 Deseja atualizar o Dashboard na internet para a galera ver? (s/n): "
    else:
        print(f" ⚠️ CONCLUÍDO COM ERROS NOS SCRIPTS: {', '.join(errors)}")
        print(" 🌗 DASHBOARD UNIFICADO GERADO COM ATUALIZAÇÃO PARCIAL!")
        prompt = " 🌐 Deseja publicar mesmo com atualização parcial? (s/n): "

    print(" ➡️ Abra o arquivo local: ./output/index.html")
    print("=" * 65)
    print()

    resp = input(prompt)
    if resp.strip().lower() not in ("s", "sim", "y", "yes"):
        return

    print(" Enviando para o GitHub Pages...")
    try:
        publish_output_dashboard()
        print(" ✅ Publicado com sucesso!")
        print(" 🌐 Link: https://Leocarneiroo.github.io/bova11-dashboard/")
        print(" (A atualização pode levar ~1 minuto para aparecer)")
    except subprocess.CalledProcessError as exc:
        print(f" ❌ Erro ao publicar (código {exc.returncode}).")
    except Exception as exc:
        print(f" ❌ Erro ao publicar: {exc}")

# ═══════════════════════════════════════
# GERADOR DO DASHBOARD UNIFICADO (index.html)
# ═══════════════════════════════════════


def gerar_index_html(tag_d1, tag_d, data_d1, data_d, update_label, **context):
    return render_index(tag_d1, tag_d, data_d1, data_d, update_label,
                        output_dir=OUTPUT_DIR, **context)


def file_version(path):
    if path.is_file():
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size, stat.st_ino
    return None


def report_versions(modules):
    versions = {}
    for module in modules:
        path = Path(OUTPUT_DIR, module["file"])
        version = file_version(path)
        if version is not None:
            versions[path.name] = version
    return versions


def stale_reports(modules, before, errors):
    """Evita abrir uma versão antiga quando um gerador falha ou não regrava o HTML."""
    after = report_versions(modules)
    failed = {Path(name).stem for name in errors}
    unavailable = []
    for module in modules:
        file = module["file"]
        owner = next((script for prefix, script in (
            ("bova11_rankings_pro_", "bova11_auto"),
            ("bova11_gex_pro_", "bova11_auto"),
            ("bova11_trade_score_", "bova11_trade_score_james"),
            ("bova11_insights_", "bova11_insights_auto"),
            ("bova11_gravity_map", "bova11_gravity"),
            ("bova11_tex_dex_vex_", "bova11_tex_dex_vex"),
            ("bova11_next.", "bova11_daily_forecast"),
            ("bova11_scoreboard.", "bova11_daily_forecast"),
        ) if file.startswith(prefix)), Path(file).stem)
        if owner in failed or file not in after or after[file] == before.get(file):
            unavailable.append(file)
    return unavailable


def mark_reference(path, ref_date):
    """Registra o corte solicitado apenas nas páginas desta geração."""
    contents = path.read_text(encoding="utf-8")
    if "bova11-ref-date" not in contents:
        meta = f'<meta name="bova11-ref-date" content="{ref_date}">'
        updated = re.sub(r"(<head(?:\s[^>]*)?>)", lambda m: m[1] + meta,
                         contents, count=1, flags=re.IGNORECASE)
        if updated != contents:
            path.write_text(updated, encoding="utf-8")


def main():
    print()
    print("=" * 65)
    print("  BOVA11 RUNNER — Orquestrador de Scripts")
    print("=" * 65)

    # 1) Auto-detect de datas
    print("\n  🔍 Detectando datas nos arquivos CSV...")
    TAG_D, TAG_D1 = discover_dates()

    if not TAG_D:
        print("  ❌ Nenhum arquivo de fechamento encontrado no diretório.")
        sys.exit(1)

    DATA_D  = format_date_label(TAG_D)
    DATA_D1 = format_date_label(TAG_D1) if TAG_D1 else "N/A"

    print(f"  📅 Coleta anterior : {TAG_D1 or 'N/A'} ({DATA_D1})")
    print(f"  📅 D   : {TAG_D} ({DATA_D})")

    if not TAG_D1:
        print("\n  ⚠️  Apenas uma data encontrada. São necessários D-1 e D.")
        sys.exit(1)

    ref_date = tag_to_iso_date(TAG_D)
    if TAG_D.lower() == normalize_tag(TAG_D):
        try:
            quotes = load_options_snapshot(DATA_DIR, ref_date)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"  ❌ Erro na planilha de cotações: {exc}")
            sys.exit(1)
        if quotes:
            print(f"  📗 XLSX de {ref_date}: {len(quotes)} contratos no arquivo.")

    missing_deps = find_missing_deps()
    if missing_deps:
        print()
        print("  ⚠️  Dependências Python ausentes neste interpretador:")
        for pkg, scripts in sorted(missing_deps.items()):
            print(f"     - {pkg}: {', '.join(scripts)}")
        print("  💡 Instale no mesmo Python do runner:")
        print(f"     {sys.executable} -m pip install numpy pandas scipy yfinance")

    # 2) Coletar todos os inputs de uma vez
    print()
    print("=" * 65)
    print("  CONFIGURAÇÃO DE SPOT")
    print("=" * 65)
    SPOT_D1 = ask_spot(f"Spot da coleta anterior ({DATA_D1})")
    SPOT_D  = ask_spot(f"Spot de D   ({DATA_D})")

    strike_min, strike_max = ask_strike_range()

    print()
    print("=" * 65)
    print(f"  Configuração confirmada:")
    print(f"    D-1 : {DATA_D1}  |  Spot D-1 : {SPOT_D1:.2f}")
    print(f"    D   : {DATA_D}   |  Spot D   : {SPOT_D:.2f}")
    print(f"    Strikes Skew   : {strike_min} – {strike_max}")
    print("=" * 65)

    upsert_spot_history(SPOT_HISTORY_FILE, ref_date=tag_to_iso_date(TAG_D1), ref_tag=TAG_D1, spot=SPOT_D1)
    upsert_spot_history(SPOT_HISTORY_FILE, ref_date=tag_to_iso_date(TAG_D), ref_tag=TAG_D, spot=SPOT_D)
    print(f"    Spot history   : {SPOT_HISTORY_FILE}")
    print("=" * 65)

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    for name in ("shared.js", "shared.css"):
        shutil.copyfile(Path(SCRIPTS_DIR, "assets", name), Path(OUTPUT_DIR, name))
    modules = build_dashboard_modules(TAG_D1, TAG_D, DATA_D1, DATA_D)
    before = report_versions(modules)
    prices_path = Path(HISTORY_DIR, "prices", f"bova11_{ref_date}.csv")
    prices_path.parent.mkdir(parents=True, exist_ok=True)
    prior_prices = file_version(prices_path)

    # 3) Definir stdin de cada script
    #
    # bova11_auto.py          → pede: spot D (único valor)
    # bova11_insights_auto.py → pede: spot D (único valor)
    # bova11_skew_history.py  → pede: strike min (Enter), strike max (Enter)
    # bova11_trade_score_james.py → pede: spot D-1, depois spot D
    #
    stdin_map = {
        "bova11_auto.py":                   f"{SPOT_D}\n",
        "bova11_insights_auto.py":          f"{SPOT_D}\n",
        "bova11_skew_history.py":           f"{strike_min}\n{strike_max}\n",
        "bova11_trade_score_james.py":      f"{SPOT_D1}\n{SPOT_D}\n",
        "bova11_quant_institucional.py":    "",  # sem stdin
        "bova11_tex_dex_vex.py":            f"{SPOT_D}\n{SPOT_D1}\n",
    }

    # Scripts que usam argparse CLI (não stdin)
    args_map = {
        "bova11_skew_history.py": [f"--ref-date={ref_date}"],
        "bova11_quant_institucional.py": [
            f"--ref-date={ref_date}",
            f"--spot-history-file={SPOT_HISTORY_FILE}",
            f"--prices-output={prices_path}",
        ],
        "bova11_oi_stats_light.py": [
            f"--data-dir={DATA_DIR}",
            f"--output={os.path.join(OUTPUT_DIR, 'bova11_oi_stats_light.html')}",
            f"--ref-date={ref_date}",
            f"--ref-tag={TAG_D}",
            f"--spot={SPOT_D}",
        ],
        "bova11_max_pain.py": [
            f"--data-dir={DATA_DIR}",
            f"--output={os.path.join(OUTPUT_DIR, 'bova11_max_pain.html')}",
            f"--ref-date={ref_date}",
            f"--ref-tag={TAG_D}",
            f"--spot={SPOT_D}",
        ],
        "bova11_gravity.py": [
            f"--data-dir={DATA_DIR}",
            f"--output={os.path.join(OUTPUT_DIR, 'bova11_gravity_map.html')}",
            f"--ref-date={ref_date}",
            f"--ref-tag={TAG_D}",
            f"--spot={SPOT_D}",
        ],
        "bova11_market_gamma.py": [
            f"--data-dir={DATA_DIR}",
            f"--output={os.path.join(OUTPUT_DIR, 'bova11_market_gamma.html')}",
            f"--ref-date={ref_date}",
            f"--ref-tag={TAG_D}",
            f"--spot={SPOT_D}",
            f"--spot-history-file={SPOT_HISTORY_FILE}",
            f"--strike-min={strike_min}",
            f"--strike-max={strike_max}",
        ],
        "bova11_diagnostico_4d.py": [
            f"--data-dir={DATA_DIR}",
            f"--output={os.path.join(OUTPUT_DIR, 'bova11_diagnostico_4d.html')}",
            f"--ref-date={ref_date}",
            f"--ref-tag={TAG_D}",
            f"--spot-d={SPOT_D}",
            f"--spot-d1={SPOT_D1}",
        ],
        "bova11_chain_oi_changes.py": [
            f"--data-dir={DATA_DIR}",
            f"--output={os.path.join(OUTPUT_DIR, 'bova11_chain_oi_changes.html')}",
            f"--ref-date={ref_date}",
            f"--ref-tag={TAG_D}",
            f"--previous-tag={TAG_D1}",
        ],
    }

    # 4) Rodar cada script em sequência
    errors = []
    for step, script_name, description in SCRIPTS:
        script_path = os.path.join(SCRIPTS_DIR, script_name)

        print()
        print(f"  {'─' * 60}")
        print(f"  🚀 [{step}] {script_name}")
        print(f"       {description}")
        print(f"  {'─' * 60}")

        if not os.path.exists(script_path):
            print(f"  ❌ Arquivo não encontrado: {script_path}")
            errors.append(script_name)
            continue

        returncode = run_script(script_path, stdin_map.get(script_name, ""), args_map.get(script_name, ()))

        if returncode == 0:
            print(f"\n  ✅ [{step}] {script_name} — CONCLUÍDO")
        else:
            print(f"\n  ❌ [{step}] {script_name} — ERRO (código {returncode})")
            errors.append(script_name)

    # 5) Separar projeções feitas no prazo de reconstruções e emissões tardias.
    try:
        from bova11_daily_forecast import generate_daily
        if "bova11_quant_institucional.py" in errors or file_version(prices_path) == prior_prices:
            raise RuntimeError("Quant não atualizou os preços nesta execução. Previsões suspensas.")
        report = generate_daily(DATA_DIR, HISTORY_DIR, OUTPUT_DIR, ref_date, TAG_D,
                                SPOT_D, SPOT_D1, prices_path)
        for warning in report["warnings"]:
            print(f"  ⚠️ Próximo pregão — {warning}")
    except Exception:
        import traceback
        traceback.print_exc()
        errors.append("bova11_daily_forecast.py")

    unavailable = stale_reports(modules, before, errors)
    if unavailable:
        print("  ⚠️ Páginas indisponíveis nesta coleta:", ", ".join(unavailable))
        if not errors:
            errors.extend(unavailable)
    # 6) Resumo final
    from datetime import datetime
    generated_at = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    update_label = generated_at if not errors else f"{generated_at} · atualização parcial"
    gerar_index_html(TAG_D1, TAG_D, DATA_D1, DATA_D, update_label,
                     ref_date=ref_date, spot=SPOT_D, unavailable=unavailable)
    for filename in ["index.html", *(m["file"] for m in modules)]:
        if filename not in unavailable:
            mark_reference(Path(OUTPUT_DIR, filename), ref_date)
    if not errors:
        from bova11_validate_site import validate_site
        check = validate_site(OUTPUT_DIR, ref_date)
        if not check.ok:
            for issue in check.errors:
                print(f"  ❌ {issue}")
            print("Publicação suspensa por erro estrutural no site.")
            return
    finalize_dashboard_run(errors)
    return

if __name__ == '__main__':
    main()
