#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Navegação unificada do dashboard BOVA11.

Exporta a lista de módulos compatível com o runner e o gerador do
``index.html`` com seis destinos, atalhos, detalhes, fallback de arquivos
indisponíveis, tema único sincronizado com os iframes e layout móvel.
Somente biblioteca padrão é usada.
"""

import html
import json
import math
import os
import re
import urllib.parse


DESTINATIONS = (
    "Hoje",
    "Próximo pregão",
    "Posições",
    "Exposições",
    "Volatilidade",
    "Placar",
)

_DESTINATION_IDS = {
    "Hoje": "hoje",
    "Próximo pregão": "proximo",
    "Posições": "posicoes",
    "Exposições": "exposicoes",
    "Volatilidade": "volatilidade",
    "Placar": "placar",
}

# Destinos visíveis diretamente na barra inferior móvel; os demais ficam em "Mais".
_MOBILE_DIRECT = ("Hoje", "Próximo pregão", "Posições", "Placar")


def _clean_tag(value):
    return "" if value is None else str(value)


def build_dashboard_modules(tag_d1, tag_d, data_d1, data_d):
    """Retorna os 15 módulos do dashboard, no formato esperado pelo runner.

    Mantém as chaves históricas ``title``, ``file``, ``group``,
    ``priority``, ``description`` e ``quick``. A ordem segue os seis
    destinos e a prioridade interna de cada um.
    """
    tag_d1 = _clean_tag(tag_d1)
    tag_d = _clean_tag(tag_d)
    str_d1 = _clean_tag(data_d1).replace("/", "")
    str_d = _clean_tag(data_d).replace("/", "")

    return [
        # Hoje
        {
            "title": "Rankings & Overview",
            "file": "bova11_rankings_pro_{}_vs_{}.html".format(tag_d1, tag_d),
            "group": "Hoje",
            "priority": 1,
            "description": "Panorama agregado de OI, IV e volume por vencimento.",
            "quick": True,
        },
        {
            "title": "Insights Analíticos",
            "file": "bova11_insights_{}_vs_{}.html".format(str_d1, str_d),
            "group": "Hoje",
            "priority": 2,
            "description": "Leitura por vencimento com os dados e a cobertura que sustentam cada conclusão.",
            "quick": True,
        },
        # Próximo pregão
        {
            "title": "Próximo pregão",
            "file": "bova11_next.html",
            "group": "Próximo pregão",
            "priority": 1,
            "description": "Cenários condicionais, frequência histórica e critérios de abstenção para o próximo pregão.",
            "quick": True,
        },
        {
            "title": "Diagnóstico 4D",
            "file": "bova11_diagnostico_4d.html",
            "group": "Próximo pregão",
            "priority": 2,
            "description": "Detalhe de pesquisa com sinais observados, cobertura e frequência histórica por cenário.",
            "quick": False,
        },
        # Posições
        {
            "title": "Chain OI Changes",
            "file": "bova11_chain_oi_changes.html",
            "group": "Posições",
            "priority": 1,
            "description": "Variação diária de OI por contrato e vencimento, separando séries comuns, novas e ausentes.",
            "quick": False,
        },
        {
            "title": "Trade Score & Bias",
            "file": "bova11_trade_score_{}_vs_{}.html".format(tag_d1, tag_d),
            "group": "Posições",
            "priority": 2,
            "description": "Pontuação heurística de liquidez, variação e qualidade do preço, com comparação de contratos idênticos.",
            "quick": True,
        },
        {
            "title": "OI Stats",
            "file": "bova11_oi_stats_light.html",
            "group": "Posições",
            "priority": 3,
            "description": "Distribuição de OI e concentração por vencimento e por strike.",
            "quick": False,
        },
        {
            "title": "Max Pain Relevance",
            "file": "bova11_max_pain.html",
            "group": "Posições",
            "priority": 4,
            "description": "Preço de menor desembolso, distância e prazo por vencimento, em pontos sem aparência de probabilidade.",
            "quick": False,
        },
        {
            "title": "Mapa Gravitacional",
            "file": "bova11_gravity_map.html",
            "group": "Posições",
            "priority": 5,
            "description": "Centros de massa de OI, GEX e DEX na mesma escala de strikes.",
            "quick": False,
        },
        # Exposições
        {
            "title": "GEX & MaxPain",
            "file": "bova11_gex_pro_{}_vs_{}.html".format(tag_d1, tag_d),
            "group": "Exposições",
            "priority": 1,
            "description": "Saldo estático, extremos e participação bruta por vencimento.",
            "quick": True,
        },
        {
            "title": "Market Gamma",
            "file": "bova11_market_gamma.html",
            "group": "Exposições",
            "priority": 2,
            "description": "Curva gamma líquida agregada e por vencimento, com distribuição por strike e simulação por spot.",
            "quick": False,
        },
        {
            "title": "GEX DEX VEX TEX CEX",
            "file": "bova11_tex_dex_vex_{}_vs_{}.html".format(tag_d1, tag_d),
            "group": "Exposições",
            "priority": 3,
            "description": "Uma grega por vez, com unidade explícita e perfis observados e modelados separados.",
            "quick": False,
        },
        # Volatilidade
        {
            "title": "Skew & IV History",
            "file": "bova11_skew_history.html",
            "group": "Volatilidade",
            "priority": 1,
            "description": "Evolução histórica de skew e IV média por data ISO, faixa e método.",
            "quick": True,
        },
        {
            "title": "Quant Institucional",
            "file": "bova11_quant_institucional.html",
            "group": "Volatilidade",
            "priority": 2,
            "description": "IV confrontada com volatilidade realizada e tendência, com fonte e último pregão comum.",
            "quick": False,
        },
        # Placar
        {
            "title": "Placar",
            "file": "bova11_scoreboard.html",
            "group": "Placar",
            "priority": 1,
            "description": "Resultados realizados, erro, faixa e histórico filtrável, separando reconstruções de emissões.",
            "quick": True,
        },
    ]


def _escape(value):
    return html.escape("" if value is None else str(value), quote=True)


def _normalize_unavailable(unavailable):
    """Aceita iterável, string única ou None e devolve nomes-base ordenados."""
    if unavailable is None:
        return []
    if isinstance(unavailable, str):
        raw_items = [unavailable]
    else:
        try:
            raw_items = list(unavailable)
        except TypeError:
            raw_items = [unavailable]
    names = set()
    for item in raw_items:
        if item is None:
            continue
        text = str(item).strip()
        if not text:
            continue
        names.add(os.path.basename(text.replace("\\", "/")))
    return sorted(names)


def _format_base_date(ref_date, data_d1, data_d):
    comparison = '<span class="meta-sub">Comparação {} → {}</span>'.format(
        _escape(data_d1), _escape(data_d)
    )
    if ref_date is not None and str(ref_date).strip():
        raw = str(ref_date).strip()
        match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", raw)
        if match:
            iso = "-".join(match.groups())
            visible = "{}/{}/{}".format(match.group(3), match.group(2), match.group(1))
            value = '<time datetime="{}">{}</time>'.format(_escape(iso), _escape(visible))
        else:
            value = "<span>{}</span>".format(_escape(raw))
    else:
        value = "<span>{}</span>".format(_escape(data_d or "não informada"))
    return value + comparison


def _format_spot(spot):
    if spot is None or str(spot).strip() == "":
        return '<span class="muted-value">não informado</span>'
    raw = str(spot).strip()
    try:
        number = float(raw.replace(",", "."))
    except (TypeError, ValueError):
        return "<span>{}</span>".format(_escape(raw))
    if not math.isfinite(number):
        return '<span class="muted-value">não informado</span>'
    formatted = "{:,.2f}".format(number).replace(",", "X").replace(".", ",").replace("X", ".")
    return '<span class="spot-value" data-value="{}">R$ {}</span>'.format(
        _escape(raw), _escape(formatted)
    )


def _render_nav(modules, unavailable_set, initial_file):
    grouped = {destination: [] for destination in DESTINATIONS}
    for module in modules:
        grouped.setdefault(module["group"], []).append(module)
    for destination in grouped:
        grouped[destination].sort(key=lambda item: item["priority"])

    shortcuts = []
    for destination in DESTINATIONS:
        group_modules = grouped.get(destination, [])
        group_unavailable = bool(group_modules) and all(
            module["file"] in unavailable_set for module in group_modules
        )
        destination_id = _DESTINATION_IDS.get(destination, "destino")
        cls = "shortcut-btn"
        extra = ""
        if group_unavailable:
            cls += " is-unavailable"
            extra = ' aria-disabled="true"'
        shortcuts.append(
            '<button type="button" class="{cls}" data-destination="{dest}" '
            'data-group-id="{gid}" onclick="openDestination(this.dataset.destination)"'
            '{extra}>{label}</button>'.format(
                cls=cls,
                dest=_escape(destination),
                gid=_escape(destination_id),
                extra=extra,
                label=_escape(destination),
            )
        )

    groups_html = []
    for destination in DESTINATIONS:
        group_modules = grouped.get(destination, [])
        if not group_modules:
            continue
        destination_id = _DESTINATION_IDS.get(destination, "destino")
        items = []
        for module in group_modules:
            file_name = module["file"]
            is_unavailable = file_name in unavailable_set
            is_active = initial_file is not None and file_name == initial_file
            classes = "module-link"
            if is_active:
                classes += " active"
            if is_unavailable:
                classes += " is-unavailable"
            attrs = [
                'type="button"',
                'class="{}"'.format(classes),
                'data-file="{}"'.format(_escape(file_name)),
                'data-destination="{}"'.format(_escape(destination)),
                'onclick="loadPage(this.dataset.file)"',
            ]
            if is_active:
                attrs.append('aria-current="page"')
            if is_unavailable:
                attrs.append('aria-disabled="true"')
            attrs.append('title="{}"'.format(_escape(module["description"])))
            if is_unavailable:
                badge = '<span class="badge badge-unavailable">indisponível</span>'
            elif module.get("quick"):
                badge = '<span class="badge badge-shortcut">atalho</span>'
            else:
                badge = '<span class="badge badge-detail">detalhe</span>'
            items.append(
                '<li><button {attrs}><span class="module-title">{title}</span>'
                '<span class="module-desc">{desc}</span>{badge}</button></li>'.format(
                    attrs=" ".join(attrs),
                    title=_escape(module["title"]),
                    desc=_escape(module["description"]),
                    badge=badge,
                )
            )
        groups_html.append(
            '<section class="nav-group" data-group="{dest_id}" aria-labelledby="group-{dest_id}">'
            '<div class="nav-group-head"><h2 class="nav-group-title" id="group-{dest_id}">{dest}</h2>'
            '<span class="nav-count">{count}</span></div>'
            '<ul class="module-list">{items}</ul></section>'.format(
                dest_id=_escape(destination_id),
                dest=_escape(destination),
                count=len(group_modules),
                items="".join(items),
            )
        )

    return (
        '<nav class="sidebar" id="sidebar" aria-label="Destinos e detalhes dos módulos">'
        '<div class="sidebar-head"><span class="nav-kicker">Navegação</span>'
        '<button type="button" class="sidebar-close" id="sidebar-close" '
        'onclick="closeSidebar()" aria-label="Fechar navegação">Fechar</button></div>'
        '<section class="nav-shortcuts" aria-label="Atalhos por destino">'
        '<p class="nav-label">Atalhos</p>'
        '<div class="shortcut-grid">{shortcuts}</div></section>'
        '<section class="nav-details" aria-label="Detalhes por destino">'
        '<p class="nav-label">Detalhes</p>{groups}</section>'
        '</nav>'.format(
            shortcuts="".join(shortcuts),
            groups="".join(groups_html),
        )
    )


def _render_bottom_nav():
    labels = {
        "Hoje": "Hoje",
        "Próximo pregão": "Próximo",
        "Posições": "Posições",
        "Placar": "Placar",
    }
    buttons = []
    for destination in _MOBILE_DIRECT:
        shortened = labels[destination]
        buttons.append(
            '<button type="button" class="bottom-btn" data-bottom-destination="{dest}" '
            'onclick="openDestination(this.dataset.bottomDestination)" '
            'aria-label="{full}">{short}</button>'.format(
                dest=_escape(destination),
                full=_escape(destination if destination != "Próximo pregão" else "Próximo pregão"),
                short=_escape(shortened),
            )
        )
    buttons.append(
        '<button type="button" class="bottom-btn" id="bottom-more" '
        'onclick="toggleSidebar()" aria-controls="sidebar" aria-expanded="false" '
        'aria-label="Mais destinos e detalhes">Mais</button>'
    )
    return (
        '<nav class="bottom-nav" aria-label="Navegação rápida">'
        + "".join(buttons)
        + "</nav>"
    )


_CSS = r"""
:root {
    --bg: #fafaf8;
    --surface: #ffffff;
    --surface-2: #f2f1ee;
    --surface-3: #e8e7e3;
    --border: rgba(0, 0, 0, 0.12);
    --border-strong: rgba(0, 0, 0, 0.22);
    --text: #1a1a18;
    --muted: #5f5d55;
    --soft: #6b6960;
    --accent: #2563eb;
    --accent-soft: rgba(37, 99, 235, 0.10);
    --danger: #b33530;
    --focus: #1d4ed8;
    --shadow: 0 14px 36px rgba(20, 20, 18, 0.10);
    --bottom-h: 56px;
    --font: 'Instrument Sans', system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    --mono: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace;
}
[data-theme="dark"] {
    --bg: #0d1117;
    --surface: #161b22;
    --surface-2: #21262d;
    --surface-3: #2b323c;
    --border: rgba(255, 255, 255, 0.14);
    --border-strong: rgba(255, 255, 255, 0.24);
    --text: #c9d1d9;
    --muted: #a8b1bd;
    --soft: #8b949e;
    --accent: #6ea8ff;
    --accent-soft: rgba(110, 168, 255, 0.15);
    --danger: #f87171;
    --focus: #93c5fd;
    --shadow: 0 18px 42px rgba(0, 0, 0, 0.40);
}
*, *::before, *::after { box-sizing: border-box; }
html, body {
    margin: 0;
    padding: 0;
    height: 100%;
    max-width: 100%;
    overflow-x: hidden;
}
html { color-scheme: light dark; }
body {
    height: 100vh;
    height: 100dvh;
    overflow: hidden;
    font-family: var(--font);
    background: var(--bg);
    color: var(--text);
    line-height: 1.4;
    -webkit-font-smoothing: antialiased;
}
button { font: inherit; color: inherit; background: none; border: 0; cursor: pointer; touch-action: manipulation; }
button:focus-visible, a:focus-visible, iframe:focus-visible {
    outline: 3px solid var(--focus);
    outline-offset: 2px;
}
[hidden] { display: none !important; }
.mono { font-family: var(--mono); }
.skip-link {
    position: absolute;
    left: 8px;
    top: -80px;
    z-index: 200;
    padding: 10px 14px;
    border-radius: 10px;
    background: var(--accent);
    color: #ffffff;
    text-decoration: none;
    font-weight: 700;
}
.skip-link:focus { top: 8px; }
.app {
    display: flex;
    flex-direction: column;
    width: 100%;
    max-width: 100%;
    height: 100%;
    min-height: 0;
}
.app-header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px 16px;
    padding: 10px 16px;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    flex-shrink: 0;
    min-width: 0;
    z-index: 20;
}
.brand-block {
    display: flex;
    flex-direction: column;
    min-width: 0;
    flex-shrink: 0;
}
.brand-mark {
    font-weight: 800;
    letter-spacing: -0.03em;
    font-size: 0.98rem;
}
.brand-sub {
    font-size: 0.68rem;
    color: var(--soft);
    text-transform: uppercase;
    letter-spacing: 0.08em;
}
.current-block { flex: 1 1 220px; min-width: 0; }
.eyebrow {
    display: block;
    font-family: var(--mono);
    font-size: 0.68rem;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--accent);
}
.current-block h1 {
    margin: 0;
    font-size: 1.12rem;
    line-height: 1.18;
    letter-spacing: -0.02em;
    overflow-wrap: anywhere;
}
.current-desc {
    margin: 2px 0 0;
    font-size: 0.76rem;
    color: var(--muted);
    overflow-wrap: anywhere;
}
.context-grid {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 14px;
    margin: 0;
    min-width: 0;
    flex: 0 1 auto;
}
.meta-item { min-width: 0; }
.meta-item dt {
    font-family: var(--mono);
    font-size: 0.62rem;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--soft);
}
.meta-item dd {
    margin: 0;
    font-family: var(--mono);
    font-size: 0.76rem;
    font-weight: 600;
    overflow-wrap: anywhere;
}
.meta-sub {
    display: block;
    font-family: var(--font);
    font-size: 0.66rem;
    font-weight: 400;
    color: var(--soft);
}
.muted-value { color: var(--soft); font-weight: 400; }
.theme-toggle {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    min-width: 44px;
    min-height: 44px;
    padding: 0 12px;
    border: 1px solid var(--border-strong);
    border-radius: 999px;
    background: var(--surface);
    color: var(--text);
    font-size: 0.78rem;
    font-weight: 600;
    flex-shrink: 0;
    transition: border-color 0.18s ease, color 0.18s ease, background 0.18s ease;
}
.theme-toggle:hover { border-color: var(--accent); color: var(--accent); }
.theme-icon { font-size: 1rem; line-height: 1; }
.workspace {
    flex: 1;
    min-height: 0;
    min-width: 0;
    display: flex;
    overflow: hidden;
}
.sidebar {
    width: 272px;
    flex: 0 0 272px;
    min-height: 0;
    overflow-y: auto;
    overscroll-behavior: contain;
    padding: 12px;
    background: var(--surface);
    border-right: 1px solid var(--border);
}
.sidebar-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 8px;
}
.nav-kicker {
    font-family: var(--mono);
    font-size: 0.66rem;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    color: var(--soft);
}
.sidebar-close {
    display: none;
    min-height: 44px;
    min-width: 44px;
    padding: 0 12px;
    border: 1px solid var(--border);
    border-radius: 999px;
    font-size: 0.78rem;
    font-weight: 600;
}
.nav-label {
    margin: 10px 0 6px;
    font-size: 0.72rem;
    font-weight: 700;
    color: var(--muted);
    text-transform: uppercase;
    letter-spacing: 0.06em;
}
.shortcut-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 6px;
}
.shortcut-btn {
    min-width: 0;
    min-height: 44px;
    padding: 7px 8px;
    border: 1px solid var(--border);
    border-radius: 10px;
    background: var(--surface-2);
    font-size: 0.76rem;
    font-weight: 600;
    line-height: 1.15;
    overflow-wrap: anywhere;
    transition: border-color 0.18s ease, background 0.18s ease, color 0.18s ease;
}
.shortcut-btn:hover { border-color: var(--accent); }
.shortcut-btn.active, .shortcut-btn[aria-current="true"] {
    border-color: var(--accent);
    background: var(--accent-soft);
    color: var(--accent);
}
.is-unavailable { opacity: 0.68; }
.shortcut-btn.is-unavailable { border-style: dashed; }
.nav-group { margin-top: 12px; }
.nav-group-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 4px;
}
.nav-group-title {
    margin: 0;
    font-size: 0.78rem;
    font-weight: 700;
    letter-spacing: 0.01em;
}
.nav-count {
    font-family: var(--mono);
    font-size: 0.68rem;
    color: var(--soft);
}
.module-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    gap: 4px;
}
.module-link {
    width: 100%;
    min-height: 44px;
    padding: 7px 9px;
    border: 1px solid transparent;
    border-radius: 10px;
    text-align: left;
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 1px 6px;
    align-items: center;
    transition: background 0.18s ease, border-color 0.18s ease;
}
.module-link:hover { background: var(--surface-2); border-color: var(--border); }
.module-link.active, .module-link[aria-current="page"] {
    background: var(--accent-soft);
    border-color: var(--accent);
}
.module-link.is-unavailable { border-style: dashed; border-color: var(--border); }
.module-title {
    font-size: 0.8rem;
    font-weight: 600;
    line-height: 1.2;
    overflow-wrap: anywhere;
}
.module-desc {
    grid-column: 1 / 2;
    font-size: 0.68rem;
    color: var(--muted);
    line-height: 1.3;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
}
.badge {
    grid-column: 2 / 3;
    grid-row: 1 / 2;
    align-self: start;
    padding: 2px 5px;
    border-radius: 999px;
    font-family: var(--mono);
    font-size: 0.58rem;
    border: 1px solid var(--border);
    color: var(--soft);
    white-space: nowrap;
}
.badge-shortcut { color: var(--accent); border-color: var(--accent); }
.badge-unavailable { color: var(--danger); border-color: var(--danger); }
.overlay {
    display: none;
    position: fixed;
    inset: 0;
    z-index: 60;
    background: rgba(13, 17, 23, 0.48);
    opacity: 0;
    visibility: hidden;
    transition: opacity 0.2s ease, visibility 0.2s ease;
}
.main-content {
    flex: 1;
    min-width: 0;
    min-height: 0;
    display: flex;
    flex-direction: column;
    padding: 12px;
    overflow: hidden;
}
.frame-shell {
    position: relative;
    flex: 1;
    min-width: 0;
    min-height: 0;
    display: flex;
    flex-direction: column;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px;
    overflow: hidden;
    box-shadow: var(--shadow);
}
.module-frame {
    display: block;
    width: 100%;
    height: 100%;
    min-width: 0;
    min-height: 0;
    flex: 1;
    border: 0;
    background: var(--surface);
}
.fallback {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: 28px 20px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    text-align: center;
    gap: 10px;
}
.fallback h2 { margin: 0; font-size: 1.08rem; }
.fallback p { margin: 0; max-width: 46ch; color: var(--muted); font-size: 0.86rem; overflow-wrap: anywhere; }
.fallback-action {
    min-height: 44px;
    padding: 0 16px;
    border-radius: 999px;
    border: 1px solid var(--accent);
    background: var(--accent-soft);
    color: var(--accent);
    font-weight: 700;
    font-size: 0.82rem;
}
.bottom-nav { display: none; }

@media (max-width: 899px) {
    .app { padding-bottom: calc(var(--bottom-h) + env(safe-area-inset-bottom, 0px)); }
    .app-header { padding: 8px 10px; gap: 6px 10px; }
    .brand-block { flex-direction: row; align-items: baseline; gap: 6px; }
    .brand-sub { display: none; }
    .current-block { flex: 1 1 150px; }
    .current-desc { display: none; }
    .context-grid {
        order: 5;
        width: 100%;
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 4px 10px;
    }
    .meta-item { display: flex; align-items: baseline; gap: 4px; min-width: 0; }
    .meta-item dd {
        min-width: 0;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
        font-size: 0.72rem;
    }
    .meta-sub { display: none; }
    .sidebar {
        position: fixed;
        top: 0;
        left: 0;
        bottom: calc(var(--bottom-h) + env(safe-area-inset-bottom, 0px));
        width: min(88vw, 320px);
        max-width: 320px;
        transform: translateX(-105%);
        transition: transform 0.22s ease;
        z-index: 70;
        border-right: 1px solid var(--border);
        border-top-right-radius: 16px;
        box-shadow: var(--shadow);
    }
    .sidebar.open { transform: translateX(0); }
    .sidebar-close { display: inline-flex; align-items: center; justify-content: center; }
    .overlay { display: block; }
    .overlay.open { opacity: 1; visibility: visible; }
    .main-content { padding: 8px; }
    .bottom-nav {
        display: grid;
        grid-template-columns: repeat(5, minmax(0, 1fr));
        gap: 2px;
        position: fixed;
        left: 0;
        right: 0;
        bottom: 0;
        z-index: 80;
        padding: 4px 4px calc(4px + env(safe-area-inset-bottom, 0px));
        background: var(--surface);
        border-top: 1px solid var(--border);
    }
    .bottom-btn {
        min-width: 0;
        min-height: 48px;
        padding: 4px 1px;
        border-radius: 10px;
        font-size: 0.72rem;
        font-weight: 700;
        line-height: 1.1;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
    }
    .bottom-btn.active, .bottom-btn[aria-current="true"] {
        background: var(--accent-soft);
        color: var(--accent);
    }
}

@media (max-width: 340px) {
    .app-header { padding: 7px 8px; }
    .theme-toggle { padding: 0 9px; font-size: 0.72rem; }
    .context-grid { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
    .bottom-btn { font-size: 0.68rem; }
}

@media (prefers-reduced-motion: reduce) {
    *, *::before, *::after {
        transition-duration: 0.001ms !important;
        animation-duration: 0.001ms !important;
        scroll-behavior: auto !important;
    }
}
"""

_JS_TEMPLATE = r"""
        const MODULES = __MODULES_JSON__;
        const MODULE_MAP = Object.fromEntries(MODULES.map(module => [module.file, module]));
        const DASHBOARD_VERSION = __VERSION_JSON__;
        const UNAVAILABLE = __UNAVAILABLE_JSON__;
        const UNAVAILABLE_SET = new Set(UNAVAILABLE);
        const INITIAL_FILE = __INITIAL_JSON__;

        function currentDark() {
            return document.documentElement.getAttribute('data-theme') === 'dark';
        }

        function updateThemeButton() {
            const button = document.getElementById('theme-toggle');
            if (!button) return;
            const dark = currentDark();
            button.setAttribute('aria-pressed', dark ? 'true' : 'false');
            const label = dark ? 'Alternar para tema claro' : 'Alternar para tema escuro';
            button.setAttribute('aria-label', label);
            button.setAttribute('title', label);
        }

        function applyTheme(dark, persist) {
            const root = document.documentElement;
            if (dark) root.setAttribute('data-theme', 'dark');
            else root.removeAttribute('data-theme');
            if (persist) {
                try { localStorage.setItem('bova11-theme', dark ? 'dark' : 'light'); } catch (e) {}
            }
            updateThemeButton();
            syncThemeToIframe();
        }

        function toggleTheme() {
            applyTheme(!currentDark(), true);
        }

        function syncThemeToIframe() {
            try {
                const iframe = document.getElementById('main-frame');
                if (!iframe || !iframe.contentWindow) return;
                const isDark = currentDark();
                iframe.contentWindow.postMessage({ type: 'bova11-theme', dark: isDark }, '*');
            } catch (e) {}
        }

        function setActiveModule(url) {
            const module = MODULE_MAP[url];
            const activeGroup = module ? module.group : null;
            document.querySelectorAll('.module-link').forEach(link => {
                const active = link.dataset.file === url;
                link.classList.toggle('active', active);
                if (active) link.setAttribute('aria-current', 'page');
                else link.removeAttribute('aria-current');
            });
            document.querySelectorAll('.shortcut-btn').forEach(button => {
                const active = activeGroup !== null && button.dataset.destination === activeGroup;
                button.classList.toggle('active', active);
                if (active) button.setAttribute('aria-current', 'true');
                else button.removeAttribute('aria-current');
            });
            const direct = ['Hoje', 'Próximo pregão', 'Posições', 'Placar'];
            document.querySelectorAll('[data-bottom-destination]').forEach(button => {
                const active = activeGroup !== null && button.dataset.bottomDestination === activeGroup;
                button.classList.toggle('active', active);
                if (active) button.setAttribute('aria-current', 'true');
                else button.removeAttribute('aria-current');
            });
            const more = document.getElementById('bottom-more');
            if (more) more.classList.toggle('active', activeGroup !== null && direct.indexOf(activeGroup) === -1);
        }

        function updateContext(url) {
            const module = MODULE_MAP[url];
            if (!module) return;
            document.title = 'BOVA11 · ' + module.title;
            const destination = document.getElementById('current-destination');
            const title = document.getElementById('current-title');
            const desc = document.getElementById('current-desc');
            if (destination) destination.textContent = module.group;
            if (title) {
                title.textContent = module.title;
                title.setAttribute('title', module.description);
            }
            if (desc) desc.textContent = module.description;
            const iframe = document.getElementById('main-frame');
            if (iframe) iframe.setAttribute('title', module.title);
        }

        function showFallback(fileName) {
            const iframe = document.getElementById('main-frame');
            const fallback = document.getElementById('fallback');
            const fallbackTitle = document.getElementById('fallback-title');
            const fallbackMessage = document.getElementById('fallback-message');
            const fallbackAction = document.getElementById('fallback-action');
            const module = fileName ? MODULE_MAP[fileName] : null;
            const nextAvailable = MODULES.find(item => !UNAVAILABLE_SET.has(item.file));
            if (iframe) {
                iframe.hidden = true;
                iframe.style.display = 'none';
                iframe.removeAttribute('data-module-file');
                iframe.removeAttribute('src');
            }
            if (fallback) {
                fallback.hidden = false;
                fallback.style.display = 'flex';
            }
            if (fallbackTitle) {
                fallbackTitle.textContent = module ? 'Módulo indisponível' : 'Nenhum módulo disponível';
            }
            if (fallbackMessage) {
                if (module) {
                    fallbackMessage.textContent = 'O arquivo ' + module.file +
                        ' não pode ser aberto nesta execução. Escolha outro módulo pelos atalhos ou detalhes.';
                } else {
                    fallbackMessage.textContent =
                        'Não há arquivo de módulo disponível para carregar. Verifique os arquivos gerados ou os nomes informados como indisponíveis.';
                }
            }
            if (fallbackAction) {
                if (nextAvailable) {
                    fallbackAction.hidden = false;
                    fallbackAction.textContent = 'Abrir módulo disponível';
                } else {
                    fallbackAction.hidden = true;
                }
            }
        }

        function hideEmbeddedChrome(doc) {
            if (!doc) return;
            doc.querySelectorAll('#theme-toggle, #theme-btn, button.theme-toggle, button.theme-btn, .theme-toggle').forEach(button => {
                button.style.display = 'none';
                button.setAttribute('aria-hidden', 'true');
            });
            if (!doc.getElementById('bova11-embedded-shell-style')) {
                const style = doc.createElement('style');
                style.id = 'bova11-embedded-shell-style';
                style.textContent =
                    '#theme-toggle, #theme-btn, button.theme-toggle, button.theme-btn, .theme-toggle { display: none !important; }' +
                    ' .page-header { display: none !important; }';
                const head = doc.head || doc.querySelector('head');
                if (head) head.appendChild(style);
            }
        }

        function checkIframe() {
            const iframe = document.getElementById('main-frame');
            if (!iframe) return;
            const current = iframe.dataset.moduleFile || '';
            if (!current) return;
            try {
                const doc = iframe.contentDocument || iframe.contentWindow.document;
                if (!doc || !doc.body || doc.body.innerHTML.trim() === '') {
                    showFallback(current);
                    return;
                }
                hideEmbeddedChrome(doc);
                syncThemeToIframe();
                requestAnimationFrame(syncThemeToIframe);
            } catch (e) {
                syncThemeToIframe();
            }
        }

        function refreshCurrentFrame() {
            const iframe = document.getElementById('main-frame');
            if (!iframe) return;
            const current = iframe.dataset.moduleFile || '';
            if (!current || UNAVAILABLE_SET.has(current)) return;
            iframe.hidden = false;
            iframe.style.display = 'block';
            iframe.src = current + '?v=' + encodeURIComponent(DASHBOARD_VERSION);
        }

        function loadPage(url) {
            const iframe = document.getElementById('main-frame');
            const fallback = document.getElementById('fallback');
            if (!MODULE_MAP[url] || UNAVAILABLE_SET.has(url)) {
                updateContext(url);
                setActiveModule(url);
                showFallback(MODULE_MAP[url] ? url : '');
                closeSidebar();
                return;
            }
            updateContext(url);
            setActiveModule(url);
            if (fallback) {
                fallback.hidden = true;
                fallback.style.display = 'none';
            }
            if (iframe) {
                iframe.hidden = false;
                iframe.style.display = 'block';
                iframe.dataset.moduleFile = url;
                iframe.setAttribute('title', MODULE_MAP[url].title);
                iframe.src = url + '?v=' + encodeURIComponent(DASHBOARD_VERSION);
            }
            closeSidebar();
        }

        function openDestination(destination) {
            const modules = MODULES.filter(module => module.group === destination);
            if (!modules.length) return;
            const available = modules.find(module => !UNAVAILABLE_SET.has(module.file));
            loadPage(available ? available.file : modules[0].file);
        }

        function openFirstAvailable() {
            const available = MODULES.find(module => !UNAVAILABLE_SET.has(module.file));
            if (available) loadPage(available.file);
            else showFallback('');
        }

        function toggleSidebar(force) {
            const sidebar = document.getElementById('sidebar');
            const overlay = document.getElementById('overlay');
            const more = document.getElementById('bottom-more');
            if (!sidebar) return;
            const open = typeof force === 'boolean' ? force : !sidebar.classList.contains('open');
            sidebar.classList.toggle('open', open);
            if (overlay) overlay.classList.toggle('open', open);
            document.body.classList.toggle('nav-open', open);
            if (more) more.setAttribute('aria-expanded', open ? 'true' : 'false');
            if (open) {
                const first = sidebar.querySelector('button');
                if (first) first.focus();
            } else if (more) {
                more.focus();
            }
        }

        function closeSidebar() {
            const sidebar = document.getElementById('sidebar');
            if (!sidebar) return;
            const wasOpen = sidebar.classList.contains('open');
            sidebar.classList.remove('open');
            const overlay = document.getElementById('overlay');
            if (overlay) overlay.classList.remove('open');
            document.body.classList.remove('nav-open');
            const more = document.getElementById('bottom-more');
            if (more) more.setAttribute('aria-expanded', 'false');
            if (wasOpen && more) more.focus();
        }

        window.addEventListener('storage', function(event) {
            if (event.key === 'bova11-theme') {
                applyTheme(event.newValue === 'dark', false);
            }
        });

        window.addEventListener('message', function(event) {
            if (!event || !event.data || event.data.type !== 'bova11-theme') return;
            if (typeof event.data.dark !== 'boolean') return;
            if (event.data.dark !== currentDark()) applyTheme(event.data.dark, true);
        });

        document.addEventListener('keydown', function(event) {
            if (event.key === 'Escape') closeSidebar();
        });

        (function initThemeState() {
            updateThemeButton();
            syncThemeToIframe();
        })();
"""


def _render_html(modules, initial_file, unavailable_list, update_label, ref_date, spot, data_d1, data_d):
    unavailable_set = set(unavailable_list)
    total = len(modules)
    available_count = sum(1 for module in modules if module["file"] not in unavailable_set)
    initial_module = next(
        (module for module in modules if initial_file and module["file"] == initial_file),
        None,
    )
    active_title = initial_module["title"] if initial_module else "Painel BOVA11"
    active_group = initial_module["group"] if initial_module else "Navegação"
    active_desc = initial_module["description"] if initial_module else (
        "Nenhum módulo disponível para carregar."
    )

    modules_json = json.dumps(modules, ensure_ascii=False).replace("<", "\\u003c")
    version_json = (
        json.dumps("" if update_label is None else str(update_label), ensure_ascii=False)
        .replace("<", "\\u003c")
    )
    unavailable_json = json.dumps(unavailable_list, ensure_ascii=False).replace("<", "\\u003c")
    initial_json = json.dumps(initial_file, ensure_ascii=False).replace("<", "\\u003c")

    if initial_file:
        iframe_html = (
            '<iframe id="main-frame" class="module-frame" title="{title}" '
            'src="{src}?v={version}" data-module-file="{file}" '
            'onload="checkIframe()"></iframe>'
        ).format(
            title=_escape(active_title),
            src=_escape(initial_file),
            version=_escape(urllib.parse.quote("" if update_label is None else str(update_label))),
            file=_escape(initial_file),
        )
        fallback_hidden = " hidden"
    else:
        iframe_html = (
            '<iframe id="main-frame" class="module-frame" title="Nenhum módulo disponível" '
            'onload="checkIframe()" hidden></iframe>'
        )
        fallback_hidden = ""

    base_date_html = _format_base_date(ref_date, data_d1, data_d)
    spot_html = _format_spot(spot)
    update_html = _escape(
        "não informado" if update_label is None or str(update_label).strip() == "" else update_label
    )
    coverage_text = "{} de {} módulos".format(available_count, total)

    body = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
    <meta name="color-scheme" content="light dark">
    <title>BOVA11 · __DOC_TITLE__</title>
    <script>
        (function() {
            try {
                var saved = localStorage.getItem('bova11-theme');
                if (saved === 'dark') document.documentElement.setAttribute('data-theme', 'dark');
                else document.documentElement.removeAttribute('data-theme');
            } catch (e) {}
        })();
    </script>
    <style>
__CSS__
    </style>
</head>
<body>
    <a class="skip-link" href="#main-content">Pular para o conteúdo</a>
    <div class="app">
        <header class="app-header">
            <div class="brand-block">
                <span class="brand-mark">BOVA11</span>
                <span class="brand-sub">Painel unificado</span>
            </div>
            <div class="current-block">
                <span class="eyebrow" id="current-destination">__ACTIVE_GROUP__</span>
                <h1 id="current-title" title="__ACTIVE_DESC__">__ACTIVE_TITLE__</h1>
                <p class="current-desc" id="current-desc">__ACTIVE_DESC__</p>
            </div>
            <dl class="context-grid" aria-label="Contexto do painel">
                <div class="meta-item"><dt>Data-base</dt><dd>__BASE_DATE__</dd></div>
                <div class="meta-item"><dt>Spot</dt><dd>__SPOT__</dd></div>
                <div class="meta-item"><dt>Cobertura</dt><dd>__COVERAGE__</dd></div>
                <div class="meta-item"><dt>Atualizado</dt><dd>__UPDATE__</dd></div>
            </dl>
            <button id="theme-toggle" class="theme-toggle" type="button" onclick="toggleTheme()" aria-label="Alternar para tema escuro" aria-pressed="false" title="Alternar tema">
                <span class="theme-icon" aria-hidden="true">◐</span>
                <span class="theme-text">Tema</span>
            </button>
        </header>
        <div class="workspace">
__NAV__
            <div class="overlay" id="overlay" onclick="closeSidebar()" aria-hidden="true"></div>
            <main class="main-content" id="main-content" tabindex="-1">
                <section class="frame-shell" id="frame-shell" aria-label="Conteúdo do módulo">
                    __IFRAME__
                    <div class="fallback" id="fallback" role="alert" aria-live="assertive"__FALLBACK_HIDDEN__>
                        <h2 id="fallback-title">__FALLBACK_TITLE__</h2>
                        <p id="fallback-message">__FALLBACK_MESSAGE__</p>
                        <button type="button" class="fallback-action" id="fallback-action" onclick="openFirstAvailable()"__FALLBACK_ACTION_HIDDEN__>Abrir módulo disponível</button>
                    </div>
                </section>
            </main>
        </div>
__BOTTOM_NAV__
    </div>
    <script>
__JS__
    </script>
</body>
</html>
"""
    if initial_file:
        fallback_title = "Módulo indisponível"
        fallback_message = "Este módulo não pôde ser carregado. Escolha outro módulo pelos atalhos ou detalhes."
        action_hidden = " hidden"
    elif available_count > 0:
        fallback_title = "Módulo indisponível"
        fallback_message = "O módulo inicial está indisponível. Use o botão para abrir um módulo disponível."
        action_hidden = ""
    else:
        fallback_title = "Nenhum módulo disponível"
        fallback_message = (
            "Não há arquivo de módulo disponível para carregar. "
            "Verifique os arquivos gerados ou os nomes informados como indisponíveis."
        )
        action_hidden = " hidden"

    nav_html = _render_nav(modules, unavailable_set, initial_file)
    js = (
        _JS_TEMPLATE.replace("__MODULES_JSON__", modules_json)
        .replace("__VERSION_JSON__", version_json)
        .replace("__UNAVAILABLE_JSON__", unavailable_json)
        .replace("__INITIAL_JSON__", initial_json)
    )
    replacements = {
        "__DOC_TITLE__": _escape(active_title),
        "__CSS__": _CSS,
        "__ACTIVE_GROUP__": _escape(active_group),
        "__ACTIVE_TITLE__": _escape(active_title),
        "__ACTIVE_DESC__": _escape(active_desc),
        "__BASE_DATE__": base_date_html,
        "__SPOT__": spot_html,
        "__COVERAGE__": _escape(coverage_text),
        "__UPDATE__": update_html,
        "__NAV__": nav_html,
        "__IFRAME__": iframe_html,
        "__FALLBACK_HIDDEN__": fallback_hidden,
        "__FALLBACK_TITLE__": _escape(fallback_title),
        "__FALLBACK_MESSAGE__": _escape(fallback_message),
        "__FALLBACK_ACTION_HIDDEN__": action_hidden,
        "__BOTTOM_NAV__": _render_bottom_nav(),
        "__JS__": js,
    }
    body = re.sub(
        r"__(?:DOC_TITLE|CSS|ACTIVE_GROUP|ACTIVE_TITLE|ACTIVE_DESC|BASE_DATE|SPOT|COVERAGE|UPDATE|NAV|IFRAME|FALLBACK_HIDDEN|FALLBACK_TITLE|FALLBACK_MESSAGE|FALLBACK_ACTION_HIDDEN|BOTTOM_NAV|JS)__",
        lambda match: replacements[match.group(0)],
        body,
    )
    return body


def gerar_index_html(
    tag_d1,
    tag_d,
    data_d1,
    data_d,
    update_label,
    *,
    output_dir,
    ref_date=None,
    spot=None,
    unavailable=(),
):
    """Gera ``index.html`` em ``output_dir`` e devolve o caminho como ``str``.

    ``unavailable`` pode ser um iterável de nomes de arquivos HTML (ou um
    único nome) que não podem abrir/carregar, mesmo que existam no disco.
    O módulo inicial é o primeiro disponível na ordem dos destinos; se
    nenhum estiver disponível, o painel mostra o estado de fallback.
    """
    modules = build_dashboard_modules(tag_d1, tag_d, data_d1, data_d)
    unavailable_list = _normalize_unavailable(unavailable)
    unavailable_set = set(unavailable_list)
    initial_file = next(
        (module["file"] for module in modules if module["file"] not in unavailable_set),
        None,
    )
    html_content = _render_html(
        modules,
        initial_file,
        unavailable_list,
        update_label,
        ref_date,
        spot,
        data_d1,
        data_d,
    )
    destination_dir = os.fspath(output_dir)
    os.makedirs(destination_dir, exist_ok=True)
    index_path = os.path.join(destination_dir, "index.html")
    with open(index_path, "w", encoding="utf-8") as handle:
        handle.write(html_content)
    return index_path
