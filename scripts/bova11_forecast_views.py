#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Páginas de leitura do próximo pregão e placar de previsões do BOVA11.

Contrato público:

    render_views(output_dir, forecast: dict, records: list[dict]) -> dict

Grava ``bova11_next.html`` e ``bova11_scoreboard.html`` em ``output_dir``.
Somente biblioteca padrão; nenhum dado é inventado, buscado ou publicado.

Regras de apresentação:
  - campos ausentes, vazios ou não finitos aparecem como indisponíveis/não
    informados, sem preenchimento automático;
  - origem, versão, modelo, regime e janela são separados no placar e nunca
    somados entre grupos diferentes;
  - abstenções permanecem no denominador da cobertura de sinal;
  - pendências não entram nas taxas enquanto não houver desfecho;
  - a leitura é condicional, sem recomendação operacional e sem inferência
    causal.
"""

from __future__ import annotations

import html
import json
import math
import unicodedata
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

__all__ = ["render_views"]

_MISSING = "Não informado"

# ─────────────────────────────────────────────────────────────────────────────
# Formatação e normalização defensiva
# ─────────────────────────────────────────────────────────────────────────────


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Sim" if value else "Não"
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        if value.is_integer():
            return str(int(value))
        return format(value, ".15g")
    if isinstance(value, (dict, list, tuple, set)):
        try:
            return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        except Exception:
            return str(value).strip()
    return str(value).strip()


def _numeric(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        raw = value.strip().replace("\u00a0", " ")
        if not raw:
            return None
        if "," in raw and "." in raw:
            if raw.rfind(",") > raw.rfind("."):
                raw = raw.replace(".", "").replace(",", ".")
            else:
                raw = raw.replace(",", "")
        elif "," in raw:
            raw = raw.replace(".", "").replace(",", ".")
        try:
            number = float(raw)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None
    return None


def _tri_bool(value: Any) -> Optional[bool]:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
        return None
    if isinstance(value, str):
        raw = _ascii_lower(value)
        if raw in ("true", "1", "sim", "yes"):
            return True
        if raw in ("false", "0", "nao", "no"):
            return False
    return None


def _ascii_lower(value: Any) -> str:
    raw = _text(value)
    decomposed = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).strip().lower()


def _fmt_num(value: Any, decimals: int = 2, *, signed: bool = False) -> str:
    number = _numeric(value)
    if number is None:
        return "—"
    formatted = f"{abs(number):,.{decimals}f}"
    if float(formatted.replace(",", "")) == 0:
        negative = False
    else:
        negative = number < 0
    localized = formatted.replace(",", "\u00a7").replace(".", ",").replace("\u00a7", ".")
    if negative:
        return "-" + localized
    if signed and number > 0:
        return "+" + localized
    return localized


def _fmt_count(value: Any) -> str:
    number = _numeric(value)
    if number is None:
        return "—"
    return _fmt_num(number, 0 if number.is_integer() else 2)


def _fmt_pct_fraction(value: Any, decimals: int = 1, *, signed: bool = False) -> str:
    number = _numeric(value)
    if number is None:
        return "—"
    return _fmt_num(number * 100.0, decimals, signed=signed) + "%"


def _fmt_ratio(numerator: int, denominator: int) -> str:
    if denominator <= 0:
        return "—"
    return f"{numerator}/{denominator} ({_fmt_num(numerator / denominator * 100.0, 1)}%)"


def _parse_iso_date(value: Any) -> Optional[date]:
    raw = _text(value)
    if len(raw) != 10 or raw[4] != "-" or raw[7] != "-":
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _meta_date(value: Any) -> Optional[str]:
    parsed = _parse_iso_date(value)
    return parsed.isoformat() if parsed else None


def _fmt_date_display(value: Any) -> str:
    raw = _text(value)
    if not raw:
        return "—"
    parsed = _parse_iso_date(raw)
    if parsed:
        return f"{parsed.day:02d}/{parsed.month:02d}/{parsed.year}"
    return raw


def _date_html(value: Any, empty: str = _MISSING) -> str:
    raw = _text(value)
    if not raw:
        return f'<span class="muted">{_esc(empty)}</span>'
    parsed = _parse_iso_date(raw)
    if parsed:
        return f'<time datetime="{_esc(parsed.isoformat())}">{_esc(_fmt_date_display(raw))}</time>'
    return _esc(raw)


def _fmt_issued(value: Any) -> str:
    raw = _text(value)
    if not raw:
        return f'<span class="muted">{_MISSING}</span>'
    display = raw
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        display = parsed.strftime("%d/%m/%Y %H:%M")
        if parsed.tzinfo is not None and parsed.utcoffset() is not None:
            offset = int(parsed.utcoffset().total_seconds() // 60)
            sign = "+" if offset >= 0 else "-"
            minutes = abs(offset)
            display += f" (UTC{sign}{minutes // 60:02d}:{minutes % 60:02d})"
    except ValueError:
        pass
    return (
        f'<time datetime="{_esc(raw)}" title="{_esc(raw)}">'
        f"{_esc(display)}</time>"
    )


def _missing_span(text: str = _MISSING) -> str:
    return f'<span class="muted">{_esc(text)}</span>'


def _value_or_missing(text: str) -> str:
    return _esc(text) if text else _missing_span()


def _raw_field(source: Dict[str, Any], key: str) -> Any:
    """Lê chave direta e, como compatibilidade, extras/extras.features."""
    if not isinstance(source, dict):
        return None
    if key in source and source.get(key) is not None:
        return source.get(key)
    extras = source.get("extras")
    if isinstance(extras, dict):
        if extras.get(key) is not None:
            return extras.get(key)
        features = extras.get("features")
        if isinstance(features, dict) and features.get(key) is not None:
            return features.get(key)
    return source.get(key) if isinstance(source, dict) else None


def _raw_present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _warnings_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        items: Iterable[Any] = value
    else:
        items = [value]
    out: List[str] = []
    for item in items:
        if item is None:
            continue
        text = _text(item)
        if text:
            out.append(text)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Origem, sinal e regime
# ─────────────────────────────────────────────────────────────────────────────

_ORIGIN_INFO: Dict[str, Dict[str, str]] = {
    "live": {
        "label": "Emissão ao vivo",
        "short": "ao vivo",
        "css": "origin-live",
        "description": (
            "Origem declarada como emissão ao vivo. A janela de corte depende do "
            "horário de emissão informado e não é recertificada por esta página."
        ),
    },
    "pre_close": {
        "label": "Emissão antes do fechamento",
        "short": "pré-fechamento",
        "css": "origin-late",
        "description": (
            "Dados ainda sujeitos a alterações. Esta emissão fica separada do "
            "placar de previsões feitas após o fechamento."
        ),
    },
    "late": {
        "label": "Emissão atrasada",
        "short": "atrasada",
        "css": "origin-late",
        "description": (
            "Emissão fora da janela declarada. Fica separada e não entra no "
            "placar prospectivo das emissões ao vivo."
        ),
    },
    "replay": {
        "label": "Reconstrução retrospectiva",
        "short": "reconstrução",
        "css": "origin-replay",
        "description": (
            "Simulação retrospectiva: não é previsão publicada antes da abertura "
            "e não deve ser contada como emissão ao vivo."
        ),
    },
    "unknown": {
        "label": "Origem não informada",
        "short": "não informada",
        "css": "origin-unknown",
        "description": (
            "Origem ausente ou não reconhecida. O grupo permanece isolado e não é "
            "somado a emissões ao vivo, atrasadas ou reconstruções."
        ),
    },
}


def _origin_info(value: Any) -> Dict[str, str]:
    raw = _text(value)
    key = _ascii_lower(raw)
    if key in _ORIGIN_INFO:
        info = dict(_ORIGIN_INFO[key])
        info["key"] = key
        info["raw"] = raw
        return info
    info = dict(_ORIGIN_INFO["unknown"])
    info["key"] = "unknown"
    info["raw"] = raw
    if raw:
        info["label"] = f"Origem não reconhecida: {raw}"
        info["description"] = (
            "Valor de origem fora de 'live', 'pre_close', 'late' e 'replay'. O grupo fica "
            "isolado e não é somado a outras origens."
        )
    return info


_SIGNAL_INFO: Dict[str, Dict[str, str]] = {
    "alta": {"label": "Alta", "symbol": "↑", "css": "sig-up", "note": "Leitura condicional de alta."},
    "queda": {"label": "Queda", "symbol": "↓", "css": "sig-down", "note": "Leitura condicional de queda."},
    "abstencao": {
        "label": "Abstenção",
        "symbol": "•",
        "css": "sig-neutral",
        "note": "Sem direção afirmada; permanece no denominador da cobertura.",
    },
    "missing": {
        "label": "Sinal não informado",
        "symbol": "?",
        "css": "sig-neutral",
        "note": "Sinal ausente no registro.",
    },
    "unknown": {
        "label": "Sinal não reconhecido",
        "symbol": "?",
        "css": "sig-neutral",
        "note": "Valor de sinal fora de alta, queda e abstenção.",
    },
}


def _signal_info(value: Any) -> Dict[str, str]:
    raw = _text(value)
    key = _ascii_lower(raw)
    if key == "abstencao":
        key = "abstencao"
    if key in ("alta", "queda", "abstencao"):
        info = dict(_SIGNAL_INFO[key])
        info["key"] = key
        info["raw"] = raw
        return info
    if not raw:
        info = dict(_SIGNAL_INFO["missing"])
        info["key"] = "missing"
        info["raw"] = raw
        return info
    info = dict(_SIGNAL_INFO["unknown"])
    info["key"] = "unknown"
    info["raw"] = raw
    info["label"] = f"Sinal não reconhecido: {raw}"
    return info


def _regime_of(raw: Dict[str, Any]) -> str:
    if not isinstance(raw, dict):
        return "Regime não informado"
    extras = raw.get("extras") if isinstance(raw.get("extras"), dict) else {}
    features = extras.get("features") if isinstance(extras.get("features"), dict) else {}
    containers = (raw, extras, features)
    for container in containers:
        if isinstance(container, dict):
            regime = _text(container.get("regime"))
            if regime:
                return regime
    for container in containers:
        if isinstance(container, dict):
            gex = _numeric(container.get("gex"))
            if gex is None:
                continue
            if gex > 0:
                return "GEX positivo"
            if gex < 0:
                return "GEX negativo"
            return "GEX neutro"
    return "Regime não informado"


# ─────────────────────────────────────────────────────────────────────────────
# CSS e scripts compartilhados
# ─────────────────────────────────────────────────────────────────────────────

_CSS = r"""
:root {
  --bg: #f4f6f8;
  --panel: #ffffff;
  --panel2: #eaeff4;
  --text: #17202a;
  --muted: #4f5e6d;
  --border: #c5d0db;
  --accent: #0a5aa8;
  --accent-soft: #e4effb;
  --ok: #0d653b;
  --ok-bg: #e2f3e9;
  --bad: #a12622;
  --bad-bg: #fbe8e6;
  --warn: #724600;
  --warn-bg: #fff3d1;
  --info: #0a4f8f;
  --info-bg: #e4effb;
  --code-bg: #eaeff4;
  --focus: #0a5aa8;
  --shadow: 0 1px 2px rgba(16, 24, 32, 0.08);
}
[data-theme="dark"] {
  --bg: #0d1117;
  --panel: #161b22;
  --panel2: #202832;
  --text: #e6edf3;
  --muted: #9aa8b6;
  --border: #30363d;
  --accent: #6cb6ff;
  --accent-soft: #12263f;
  --ok: #56d364;
  --ok-bg: #122a1c;
  --bad: #ff7b72;
  --bad-bg: #32191a;
  --warn: #e3b341;
  --warn-bg: #2d2412;
  --info: #79c0ff;
  --info-bg: #12263f;
  --code-bg: #1f2630;
  --focus: #79c0ff;
  --shadow: 0 1px 2px rgba(0, 0, 0, 0.4);
}
* { box-sizing: border-box; }
html { background: var(--bg); }
body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  font-size: 16px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}
.page { width: 100%; max-width: 1200px; margin: 0 auto; padding: 18px 16px 48px; }
.skip-link {
  position: absolute;
  left: 8px;
  top: -60px;
  z-index: 2000;
  background: var(--panel);
  color: var(--text);
  border: 2px solid var(--focus);
  border-radius: 8px;
  padding: 10px 14px;
}
.skip-link:focus { top: 8px; }
#theme-toggle {
  position: fixed;
  top: 12px;
  right: 12px;
  z-index: 1000;
  width: 44px;
  height: 44px;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel);
  color: var(--text);
  font-size: 1.25rem;
  line-height: 1;
  cursor: pointer;
  box-shadow: var(--shadow);
}
#theme-toggle:hover { border-color: var(--accent); color: var(--accent); }
header.page-header {
  padding-right: 56px;
  margin-bottom: 18px;
  border-bottom: 1px solid var(--border);
  padding-bottom: 14px;
}
h1 { font-size: 1.75rem; line-height: 1.2; margin: 0 0 6px; }
h2 { font-size: 1.2rem; line-height: 1.3; margin: 26px 0 10px; }
h3 { font-size: 1.02rem; line-height: 1.35; margin: 0 0 6px; }
p { margin: 8px 0; }
.subtitle { color: var(--muted); margin: 0; }
.muted { color: var(--muted); }
.small { font-size: 0.86rem; }
.section-note { color: var(--muted); font-size: 0.9rem; margin-top: 4px; }
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(210px, 100%), 1fr));
  gap: 12px;
  margin: 14px 0;
}
.card {
  min-width: 0;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 14px;
  box-shadow: var(--shadow);
}
.card .label {
  color: var(--muted);
  font-size: 0.82rem;
  font-weight: 700;
  letter-spacing: 0.02em;
  margin-bottom: 4px;
}
.card .value { font-size: 1.28rem; font-weight: 750; line-height: 1.3; }
.card .sub { color: var(--muted); font-size: 0.87rem; margin-top: 4px; }
.callout {
  border: 1px solid var(--border);
  border-left-width: 5px;
  border-radius: 10px;
  padding: 12px 14px;
  margin: 12px 0;
  background: var(--panel);
}
.callout.info { border-left-color: var(--info); background: var(--info-bg); }
.callout.ok { border-left-color: var(--ok); background: var(--ok-bg); }
.callout.warn { border-left-color: var(--warn); background: var(--warn-bg); }
.callout.bad { border-left-color: var(--bad); background: var(--bad-bg); }
.callout-title { font-weight: 750; margin: 0 0 4px; }
.callout ul { margin: 6px 0 0; padding-left: 20px; }
.callout li { margin: 3px 0; }
.pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 1px solid currentColor;
  border-radius: 999px;
  padding: 2px 9px;
  font-size: 0.84rem;
  font-weight: 700;
  line-height: 1.45;
  white-space: normal;
}
.sig-up { color: var(--ok); background: var(--ok-bg); }
.sig-down { color: var(--bad); background: var(--bad-bg); }
.sig-neutral { color: var(--muted); background: var(--panel2); }
.origin-live { color: var(--ok); background: var(--ok-bg); }
.origin-late { color: var(--warn); background: var(--warn-bg); }
.origin-replay { color: var(--info); background: var(--info-bg); }
.origin-unknown { color: var(--muted); background: var(--panel2); }
.table-wrap {
  width: 100%;
  max-width: 100%;
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--panel);
  margin: 10px 0 16px;
}
table { border-collapse: collapse; width: 100%; }
caption {
  text-align: left;
  color: var(--muted);
  padding: 10px 12px;
  border-bottom: 1px solid var(--border);
  font-size: 0.9rem;
}
th, td {
  padding: 9px 10px;
  border-bottom: 1px solid var(--border);
  text-align: left;
  vertical-align: top;
}
thead th {
  background: var(--panel2);
  font-size: 0.84rem;
  white-space: nowrap;
}
tbody tr:last-child th, tbody tr:last-child td { border-bottom: 0; }
tbody th[scope="row"] { font-weight: 650; color: var(--muted); width: 34%; }
table.detail td, table.detail th { padding: 8px 10px; }
table.scoreboard { min-width: 1180px; font-size: 0.9rem; }
table.scoreboard td.num, table.scoreboard th.num { text-align: right; white-space: nowrap; }
table.scoreboard td.dates, table.scoreboard td.last-error { min-width: 150px; max-width: 280px; }
table.scoreboard td.last-error { white-space: normal; }
tr.group-start td, tr.group-start th { border-top: 2px solid var(--border); }
code, .hash {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.86em;
  background: var(--code-bg);
  border-radius: 5px;
  padding: 1px 4px;
  word-break: break-all;
  white-space: pre-wrap;
}
.reason {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  margin: 0;
}
.controls {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: 10px;
  margin: 14px 0;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--panel);
}
.field { display: flex; flex-direction: column; gap: 4px; min-width: min(180px, 100%); flex: 1 1 150px; }
.field label { color: var(--muted); font-size: 0.84rem; font-weight: 700; }
select, button {
  min-height: 44px;
  font: inherit;
  color: var(--text);
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  max-width: 100%;
}
select { width: 100%; }
button { cursor: pointer; }
button:hover { border-color: var(--accent); color: var(--accent); }
.period-group { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.period-group .group-label { color: var(--muted); font-size: 0.84rem; font-weight: 700; width: 100%; }
.period-btn[aria-pressed="true"] {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 750;
}
a { color: var(--accent); }
a:focus-visible, button:focus-visible, select:focus-visible, summary:focus-visible {
  outline: 3px solid var(--focus);
  outline-offset: 2px;
}
details {
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel);
  padding: 10px 12px;
  margin: 12px 0;
}
summary { cursor: pointer; font-weight: 700; min-height: 32px; }
details ul { padding-left: 20px; }
.scenario-list { list-style: none; padding: 0; margin: 12px 0; display: grid; gap: 10px; }
.scenario {
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 12px 14px;
  background: var(--panel);
}
.scenario.observed { border-color: var(--accent); box-shadow: inset 4px 0 0 var(--accent); }
.footer-links { margin-top: 28px; padding-top: 14px; border-top: 1px solid var(--border); }
.legend { display: flex; flex-wrap: wrap; gap: 8px; margin: 8px 0; }
@media (max-width: 600px) {
  .page { padding: 14px 12px 40px; }
  h1 { font-size: 1.45rem; }
  h2 { font-size: 1.1rem; }
  .card .value { font-size: 1.16rem; }
  .controls { padding: 10px; }
}
@media (prefers-reduced-motion: reduce) {
  * { scroll-behavior: auto !important; transition: none !important; animation: none !important; }
}
"""

_THEME_JS = r"""
function setBova11Theme(dark, persist) {
  if (dark) {
    document.documentElement.setAttribute('data-theme', 'dark');
  } else {
    document.documentElement.removeAttribute('data-theme');
  }
  var button = document.getElementById('theme-toggle');
  if (button) {
    button.setAttribute('aria-pressed', dark ? 'true' : 'false');
    button.title = dark ? 'Alternar para tema claro' : 'Alternar para tema escuro';
  }
  if (persist) {
    try { localStorage.setItem('bova11-theme', dark ? 'dark' : 'light'); } catch (e) {}
  }
}
function toggleTheme() {
  var dark = document.documentElement.getAttribute('data-theme') !== 'dark';
  setBova11Theme(dark, true);
  try {
    if (window.parent && window.parent !== window) {
      window.parent.postMessage({ type: 'bova11-theme', dark: dark }, '*');
    }
  } catch (e) {}
}
(function () {
  var saved = null;
  try { saved = localStorage.getItem('bova11-theme'); } catch (e) {}
  setBova11Theme(saved === 'dark', false);
  window.addEventListener('message', function (event) {
    if (event && event.data && event.data.type === 'bova11-theme') {
      setBova11Theme(!!event.data.dark, false);
    }
  });
})();
"""

_FILTER_JS = r"""
(function () {
  var rows = Array.prototype.slice.call(document.querySelectorAll('tr[data-period]'));
  var periodButtons = Array.prototype.slice.call(document.querySelectorAll('[data-period-btn]'));
  var selects = Array.prototype.slice.call(document.querySelectorAll('select[data-filter]'));
  var status = document.getElementById('filter-status');
  var empty = document.getElementById('empty-filter');
  if (!rows.length) { return; }
  var activePeriod = 'all';
  function applyFilters() {
    var values = {};
    selects.forEach(function (select) {
      values[select.getAttribute('data-filter')] = select.value;
    });
    var groups = {};
    var visible = 0;
    rows.forEach(function (row) {
      var show = row.getAttribute('data-period') === activePeriod;
      if (show) {
        selects.forEach(function (select) {
          var key = select.getAttribute('data-filter');
          if (values[key] && row.getAttribute('data-' + key) !== values[key]) {
            show = false;
          }
        });
      }
      if (show) {
        row.hidden = false;
        visible += 1;
        groups[row.getAttribute('data-group')] = true;
      } else {
        row.hidden = true;
      }
    });
    var count = Object.keys(groups).length;
    if (status) {
      var periodText = activePeriod === 'all' ? 'todos os pregões encerrados' : activePeriod + ' pregões encerrados';
      status.textContent = count + (count === 1 ? ' grupo exibido' : ' grupos exibidos') + ' · janela: ' + periodText;
    }
    if (empty) { empty.hidden = visible > 0; }
  }
  periodButtons.forEach(function (button) {
    button.addEventListener('click', function () {
      activePeriod = button.getAttribute('data-period-btn');
      periodButtons.forEach(function (other) {
        other.setAttribute('aria-pressed', other === button ? 'true' : 'false');
      });
      applyFilters();
    });
  });
  selects.forEach(function (select) {
    select.addEventListener('change', applyFilters);
  });
  applyFilters();
})();
"""


def _page_shell(title: str, body_html: str, meta_ref: Optional[str], extra_js: str = "") -> str:
    meta = (
        f'\n  <meta name="bova11-ref-date" content="{_esc(meta_ref)}">' if meta_ref else ""
    )
    script_extra = f"\n<script>\n{extra_js}\n</script>" if extra_js else ""
    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta name="color-scheme" content="light dark">{meta}
  <title>{_esc(title)}</title>
  <style>{_CSS}</style>
</head>
<body>
<a class="skip-link" href="#conteudo">Ir para o conteúdo</a>
<button id="theme-toggle" type="button" onclick="toggleTheme()" aria-label="Alternar tema claro e escuro" title="Alternar tema claro e escuro" aria-pressed="false">◐</button>
<main id="conteudo" class="page">
{body_html}
</main>
<script>{_THEME_JS}</script>{script_extra}
</body>
</html>
"""


# ─────────────────────────────────────────────────────────────────────────────
# Página "Próximo pregão"
# ─────────────────────────────────────────────────────────────────────────────


def _warning_box(items: List[str], title: str, css_class: str = "callout warn") -> str:
    if not items:
        return ""
    lis = "".join(f"<li>{_esc(item)}</li>" for item in items)
    return (
        f'<div class="{css_class}" role="note">'
        f'<p class="callout-title">{_esc(title)}</p>'
        f"<ul>{lis}</ul></div>"
    )


def _signal_pill(signal: Dict[str, str]) -> str:
    return (
        f'<span class="pill {_esc(signal["css"])}" '
        f'data-signal="{_esc(signal["key"])}">'
        f'{_esc(signal["symbol"])} {_esc(signal["label"])}</span>'
    )


def _origin_pill(origin: Dict[str, str]) -> str:
    return (
        f'<span class="pill {_esc(origin["css"])}" '
        f'data-origin="{_esc(origin["key"])}">{_esc(origin["label"])}</span>'
    )


def _hit_html(value: Optional[bool]) -> str:
    if value is True:
        return '<span class="pill sig-up" data-hit="true">Acerto direcional</span>'
    if value is False:
        return '<span class="pill sig-down" data-hit="false">Erro direcional</span>'
    return '<span class="pill sig-neutral" data-hit="none">Não avaliado ou pendente</span>'


def _in_range_html(value: Optional[bool]) -> str:
    if value is True:
        return '<span class="pill sig-up" data-in-range="true">Dentro da faixa</span>'
    if value is False:
        return '<span class="pill sig-down" data-in-range="false">Fora da faixa</span>'
    return '<span class="pill sig-neutral" data-in-range="none">Não avaliada ou pendente</span>'


def _parse_forecast(raw_forecast: Any) -> Dict[str, Any]:
    raw = raw_forecast if isinstance(raw_forecast, dict) else {}

    date_raw = _text(raw.get("date"))
    target_raw = _text(raw.get("target_date"))
    spot = _numeric(raw.get("spot"))
    prev_spot_raw = _raw_field(raw, "prev_spot")
    prev_spot = _numeric(prev_spot_raw)
    model = _text(raw.get("model"))
    version = _text(raw.get("version"))
    signal = _signal_info(raw.get("signal"))
    p_up_raw = raw.get("p_up")
    p_up = _numeric(p_up_raw)
    lower = _numeric(raw.get("lower"))
    upper = _numeric(raw.get("upper"))
    reason = _text(raw.get("reason"))
    source_hash = _text(raw.get("source_hash"))
    issued_at = _text(raw.get("issued_at"))
    origin = _origin_info(raw.get("origin"))
    actual_close = _numeric(raw.get("actual_close"))
    actual_return = _numeric(raw.get("actual_return"))
    hit = _tri_bool(raw.get("hit"))
    in_range = _tri_bool(raw.get("in_range"))

    oi_total = _numeric(_raw_field(raw, "oi_total"))
    pcr_oi = _numeric(_raw_field(raw, "pcr_oi"))
    gex = _numeric(_raw_field(raw, "gex"))
    dex = _numeric(_raw_field(raw, "dex"))
    iv_coverage = _numeric(_raw_field(raw, "iv_coverage"))
    input_warnings = _warnings_list(_raw_field(raw, "warnings"))

    gaps: List[str] = []
    if not date_raw:
        gaps.append("Data-base (date) não informada.")
    if not target_raw:
        gaps.append("Data-alvo (target_date) não informada; o próximo pregão não é presumido.")
    if spot is None:
        gaps.append("Spot não informado ou não numérico.")
    if not model:
        gaps.append("Modelo não informado.")
    if not version:
        gaps.append("Versão não informada.")
    if signal["key"] == "missing":
        gaps.append("Sinal não informado.")
    elif signal["key"] == "unknown":
        gaps.append("Sinal fora dos valores esperados (alta, queda, abstenção).")
    elif signal["key"] in ("alta", "queda") and p_up is None:
        gaps.append("Probabilidade de alta (p_up) não informada para sinal direcional.")
    if lower is None and upper is None:
        gaps.append("Faixa de fechamento (lower/upper) não informada.")
    elif lower is None or upper is None:
        gaps.append("Faixa de fechamento incompleta: falta um dos limites.")
    if not source_hash:
        gaps.append("Hash da fonte (source_hash) não informado.")
    if not issued_at:
        gaps.append("Horário de emissão (issued_at) não informado.")
    if origin["key"] == "unknown":
        gaps.append("Origem (origin) ausente ou não reconhecida.")

    checks: List[str] = []
    base_date = _parse_iso_date(date_raw)
    target_date = _parse_iso_date(target_raw)
    if base_date and target_date and target_date <= base_date:
        checks.append("A data-alvo não é posterior à data-base.")
    if spot is not None and spot <= 0:
        checks.append("Spot não positivo.")
    if _raw_present(prev_spot_raw) and prev_spot is None:
        checks.append("Spot anterior (prev_spot) não numérico.")
    elif prev_spot is not None and prev_spot <= 0:
        checks.append("Spot anterior (prev_spot) não positivo.")
    if p_up is not None and (p_up < 0 or p_up > 1):
        checks.append("Probabilidade de alta (p_up) fora do intervalo 0–1.")
    if lower is not None and upper is not None and lower > upper:
        checks.append("Limite inferior da faixa acima do limite superior.")
    if any(limit is not None and limit <= 0 for limit in (lower, upper)):
        checks.append("A faixa contém limite não positivo.")
    if iv_coverage is not None and (iv_coverage < 0 or iv_coverage > 1):
        checks.append("Cobertura de IV (iv_coverage) fora do intervalo 0–1.")

    range_valid = (
        lower is not None
        and upper is not None
        and lower > 0
        and upper > 0
        and lower <= upper
    )

    return {
        "raw": raw,
        "date_raw": date_raw,
        "target_raw": target_raw,
        "base_date": base_date,
        "target_date": target_date,
        "spot": spot,
        "prev_spot": prev_spot,
        "prev_spot_raw": prev_spot_raw,
        "model": model,
        "version": version,
        "signal": signal,
        "p_up": p_up,
        "p_up_raw": p_up_raw,
        "lower": lower,
        "upper": upper,
        "range_valid": range_valid,
        "reason": reason,
        "source_hash": source_hash,
        "issued_at": issued_at,
        "origin": origin,
        "actual_close": actual_close,
        "actual_return": actual_return,
        "hit": hit,
        "in_range": in_range,
        "oi_total": oi_total,
        "pcr_oi": pcr_oi,
        "gex": gex,
        "dex": dex,
        "iv_coverage": iv_coverage,
        "input_warnings": input_warnings,
        "gaps": gaps,
        "checks": checks,
    }


def _price_text(value: Optional[float]) -> str:
    if value is None:
        return _MISSING
    return f"R$ {_fmt_num(value, 2)}"


def _spot_card_sub(ctx: Dict[str, Any]) -> str:
    spot = ctx["spot"]
    prev = ctx["prev_spot"]
    if spot is None:
        return "Sem spot informado."
    if prev is None:
        if _raw_present(ctx["prev_spot_raw"]):
            return "Variação indisponível: spot anterior inválido."
        return "Spot anterior não informado."
    if prev <= 0:
        return "Variação indisponível: spot anterior não positivo."
    variation = spot / prev - 1.0
    absolute = spot - prev
    return (
        "Variação frente ao spot anterior: "
        f"{_fmt_pct_fraction(variation, 2, signed=True)} "
        f"({_fmt_num(absolute, 2, signed=True)} R$)"
    )


def _range_width_text(ctx: Dict[str, Any]) -> str:
    if not ctx["range_valid"]:
        return "Largura indisponível: faixa ausente ou inconsistente."
    spot = ctx["spot"]
    if spot is None or spot <= 0:
        return "Largura relativa indisponível sem spot positivo."
    lower, upper = ctx["lower"], ctx["upper"]
    return (
        "Largura total informada: "
        f"{_fmt_pct_fraction((upper - lower) / spot, 2)} do spot "
        f"(R$ {_fmt_num(upper - lower, 2)})."
    )


def _scenario_items(ctx: Dict[str, Any]) -> str:
    if not ctx["range_valid"]:
        return (
            '<p class="callout warn" role="note">Cenários condicionais indisponíveis: '
            "a faixa de fechamento precisa de limites inferior e superior válidos.</p>"
        )
    lower, upper = ctx["lower"], ctx["upper"]
    actual = ctx["actual_close"]
    below = "below"
    inside = "inside"
    above = "above"
    observed = None
    if actual is not None:
        if actual < lower:
            observed = below
        elif actual > upper:
            observed = above
        else:
            observed = inside
    items = [
        (
            below,
            f"Abaixo da faixa informada (fechamento menor que R$ {_fmt_num(lower, 2)})",
            "Registra surpresa negativa frente à faixa. Observar evidências, liquidez e "
            "cobertura dos dados; o cenário não afirma direção futura.",
        ),
        (
            inside,
            f"Dentro da faixa informada (R$ {_fmt_num(lower, 2)} a R$ {_fmt_num(upper, 2)}, inclusive)",
            "Movimento compatível com a faixa histórica informada. Isso não valida direção "
            "nem garante repetição do tamanho do movimento.",
        ),
        (
            above,
            f"Acima da faixa informada (fechamento maior que R$ {_fmt_num(upper, 2)})",
            "Registra surpresa positiva frente à faixa. Observar evidências, liquidez e "
            "cobertura dos dados; o cenário não afirma direção futura.",
        ),
    ]
    parts = ['<ul class="scenario-list">']
    for key, title, text in items:
        css = "scenario observed" if observed == key else "scenario"
        badge = (
            '<p><span class="pill sig-neutral">Cenário correspondente ao fechamento informado</span></p>'
            if observed == key
            else ""
        )
        parts.append(
            f'<li class="{css}" data-scenario="{_esc(key)}"><h3>{_esc(title)}</h3>'
            f"<p>{_esc(text)}</p>{badge}</li>"
        )
    parts.append("</ul>")
    return "".join(parts)


def _detail_row(label: str, value_html: str, field: Optional[str] = None) -> str:
    attr = f' data-field="{_esc(field)}"' if field else ""
    return f'<tr><th scope="row">{_esc(label)}</th><td{attr}>{value_html}</td></tr>'


def _render_next_html(forecast: Any) -> str:
    ctx = _parse_forecast(forecast)
    signal = ctx["signal"]
    origin = ctx["origin"]

    # Banner de origem
    origin_css = origin["css"]
    if origin_css == "origin-live":
        origin_box_class = "callout info"
    else:
        origin_box_class = "callout warn"
    origin_banner = (
        f'<section class="{origin_box_class}" role="note" aria-label="Origem do registro">'
        f'<p class="callout-title">{_esc(origin["label"])}</p>'
        f'<p>{_esc(origin["description"])}</p>'
        "</section>"
    )

    warnings_html = _warning_box(ctx["input_warnings"], "Avisos informados no registro", "callout warn")
    gaps_html = _warning_box(ctx["gaps"], "Campos ausentes na entrada", "callout info")
    checks_html = _warning_box(ctx["checks"], "Verificações automáticas da página", "callout warn")

    # Cartões de resumo
    target_display = _date_html(ctx["target_raw"])
    signal_sub = signal["note"]
    if ctx["p_up"] is not None and signal["key"] in ("alta", "queda", "abstencao"):
        p_up_display = _fmt_pct_fraction(ctx["p_up"], 1)
    elif ctx["p_up"] is not None:
        p_up_display = _fmt_pct_fraction(ctx["p_up"], 1)
    else:
        p_up_display = _MISSING
    p_up_sub = "Probabilidade informada pelo modelo; não há garantia de calibração."
    if ctx["p_up"] is None:
        p_up_sub = "Valor não informado no registro."

    if ctx["range_valid"]:
        range_display = f"R$ {_fmt_num(ctx['lower'], 2)} a R$ {_fmt_num(ctx['upper'], 2)}"
    else:
        range_display = "Indisponível"
    range_sub = _range_width_text(ctx)

    if ctx["iv_coverage"] is not None:
        iv_display = _fmt_pct_fraction(ctx["iv_coverage"], 1)
        iv_sub = "Cobertura de IV informada (fração do OI)."
        if 0 <= ctx["iv_coverage"] < 1:
            iv_sub += " Cobertura parcial."
    else:
        iv_display = _MISSING
        iv_sub = "Cobertura de IV não informada."

    if ctx["oi_total"] is not None:
        oi_display = _fmt_count(ctx["oi_total"])
    else:
        oi_display = _MISSING
    if ctx["pcr_oi"] is not None:
        pcr_display = _fmt_num(ctx["pcr_oi"], 3)
    else:
        pcr_display = _MISSING
    gex_display = _fmt_num(ctx["gex"], 2) if ctx["gex"] is not None else _MISSING
    dex_display = _fmt_num(ctx["dex"], 2) if ctx["dex"] is not None else _MISSING

    cards = f"""
    <div class="grid">
      <div class="card"><div class="label">Data-base (D)</div><div class="value">{_date_html(ctx['date_raw'])}</div><div class="sub">Sessão de referência do registro.</div></div>
      <div class="card"><div class="label">Próximo pregão (alvo)</div><div class="value">{target_display}</div><div class="sub">Data-alvo informada; nenhuma data é presumida.</div></div>
      <div class="card"><div class="label">Spot informado</div><div class="value">{_esc(_price_text(ctx['spot']))}</div><div class="sub">{_esc(_spot_card_sub(ctx))}</div></div>
      <div class="card"><div class="label">Sinal</div><div class="value">{_signal_pill(signal)}</div><div class="sub">{_esc(signal_sub)}</div></div>
      <div class="card"><div class="label">Probabilidade de alta (p_up)</div><div class="value">{_esc(p_up_display)}</div><div class="sub">{_esc(p_up_sub)}</div></div>
      <div class="card"><div class="label">Faixa de fechamento</div><div class="value">{_esc(range_display)}</div><div class="sub">{_esc(range_sub)}</div></div>
    </div>
    """

    evidence_rows = [
        _detail_row("Data-base (date)", _date_html(ctx["date_raw"]), "date"),
        _detail_row("Próximo pregão (target_date)", _date_html(ctx["target_raw"]), "target_date"),
        _detail_row("Spot (spot)", _esc(_price_text(ctx["spot"])), "spot"),
        _detail_row(
            "Spot anterior (prev_spot)",
            _esc(_price_text(ctx["prev_spot"])),
            "prev_spot",
        ),
        _detail_row("Modelo (model)", _esc(ctx["model"]) if ctx["model"] else _missing_span(), "model"),
        _detail_row("Versão (version)", _esc(ctx["version"]) if ctx["version"] else _missing_span(), "version"),
        _detail_row("Sinal (signal)", _signal_pill(signal), "signal"),
        _detail_row("Origem (origin)", _origin_pill(origin), "origin"),
        _detail_row("Probabilidade de alta (p_up)", _esc(p_up_display), "p_up"),
        _detail_row(
            "Limite inferior (lower)",
            _esc(_price_text(ctx["lower"])),
            "lower",
        ),
        _detail_row(
            "Limite superior (upper)",
            _esc(_price_text(ctx["upper"])),
            "upper",
        ),
        _detail_row(
            "Motivo (reason)",
            f'<p class="reason">{_esc(ctx["reason"])}</p>' if ctx["reason"] else _missing_span(),
            "reason",
        ),
        _detail_row(
            "Hash da fonte (source_hash)",
            f'<code class="hash">{_esc(ctx["source_hash"])}</code>' if ctx["source_hash"] else _missing_span(),
            "source_hash",
        ),
        _detail_row("Emitido em (issued_at)", _fmt_issued(ctx["issued_at"]), "issued_at"),
        _detail_row("OI total (oi_total)", _esc(oi_display), "oi_total"),
        _detail_row("PCR de OI (pcr_oi)", _esc(pcr_display), "pcr_oi"),
        _detail_row("GEX informado (gex)", _esc(gex_display), "gex"),
        _detail_row("DEX informado (dex)", _esc(dex_display), "dex"),
        _detail_row("OI com IV filtrada por liquidez (spread relativo até 50%)", _esc(iv_display), "iv_coverage"),
    ]
    evidence_html = (
        '<div class="table-wrap"><table class="detail">'
        "<caption>Campos do registro e evidências informadas. Unidades de GEX e DEX "
        "seguem a fonte original e não são convertidas nesta página.</caption>"
        "<tbody>" + "".join(evidence_rows) + "</tbody></table></div>"
    )

    # Realização
    has_actual = any(
        value is not None
        for value in (ctx["actual_close"], ctx["actual_return"], ctx["hit"], ctx["in_range"])
    )
    if has_actual:
        actual_cards = f"""
        <div class="grid">
          <div class="card"><div class="label">Fechamento realizado</div><div class="value">{_esc(_price_text(ctx['actual_close']))}</div><div class="sub">Valor informado no registro.</div></div>
          <div class="card"><div class="label">Retorno realizado</div><div class="value">{_esc(_fmt_pct_fraction(ctx['actual_return'], 2, signed=True))}</div><div class="sub">Fração convertida em percentual.</div></div>
          <div class="card"><div class="label">Direção (hit)</div><div class="value">{_hit_html(ctx['hit'])}</div><div class="sub">Compara sinal e retorno quando informado.</div></div>
          <div class="card"><div class="label">Faixa (in_range)</div><div class="value">{_in_range_html(ctx['in_range'])}</div><div class="sub">Limites inclusivos quando avaliados.</div></div>
        </div>
        """
        if any(
            value is None
            for value in (ctx["actual_close"], ctx["actual_return"], ctx["hit"], ctx["in_range"])
        ):
            actual_note = (
                '<p class="callout info" role="note">Parte dos campos de realização não foi '
                "informada; os ausentes permanecem não avaliados.</p>"
            )
        else:
            actual_note = ""
        realization_html = actual_cards + actual_note
    else:
        realization_html = (
            '<p class="callout info" role="note">Realização pendente: não há fechamento, '
            "retorno, acerto ou avaliação de faixa informados para este registro.</p>"
        )

    # Detalhes/realização no quadro de evidências também
    realization_rows = [
        _detail_row("Fechamento realizado (actual_close)", _esc(_price_text(ctx["actual_close"])), "actual_close"),
        _detail_row("Retorno realizado (actual_return)", _esc(_fmt_pct_fraction(ctx["actual_return"], 2, signed=True)), "actual_return"),
        _detail_row("Acerto direcional (hit)", _hit_html(ctx["hit"]), "hit"),
        _detail_row("Dentro da faixa (in_range)", _in_range_html(ctx["in_range"]), "in_range"),
    ]
    realization_table = (
        '<div class="table-wrap"><table class="detail">'
        "<caption>Realização informada no registro (sem cálculo adicional de preço).</caption>"
        "<tbody>" + "".join(realization_rows) + "</tbody></table></div>"
    )

    body = f"""
    <header class="page-header">
      <h1>Próximo pregão — leitura condicional</h1>
      <p class="subtitle">BOVA11 · leitura diária com evidências, origem explícita e cenários condicionais. Conteúdo informativo, sem indicação operacional.</p>
    </header>

    {origin_banner}
    {warnings_html}
    {checks_html}
    {gaps_html}

    <h2>Resumo do registro</h2>
    {cards}

    <h2>Cenários condicionais</h2>
    <p class="section-note">Os cenários descrevem apenas posições relativas à faixa informada. Não constituem alvo, stop, garantia de cobertura nem recomendação de negociação.</p>
    {_scenario_items(ctx)}

    <h2>Realização</h2>
    {realization_html}
    {realization_table}

    <h2>Evidências do registro</h2>
    {evidence_html}

    <details>
      <summary>Como interpretar esta leitura</summary>
      <ul>
        <li>A origem <strong>reconstrução retrospectiva</strong> não é uma previsão publicada antes da abertura; emissões atrasadas ficam fora do placar prospectivo.</li>
        <li>Campos ausentes permanecem como não informados; não há preenchimento com zero, data presumida ou valor de outra fonte.</li>
        <li>A probabilidade de alta é a probabilidade informada pelo modelo; calibração não é garantida por esta página.</li>
        <li>A faixa descreve uma referência histórica informada, não mínima, máxima ou garantia de cobertura.</li>
        <li>Um caso isolado ou uma surpresa frente à faixa não estabelece relação causal.</li>
      </ul>
    </details>

    <footer class="footer-links">
      <p><a href="bova11_scoreboard.html">Abrir placar de previsões</a></p>
    </footer>
    """
    return _page_shell(
        "Próximo pregão · BOVA11",
        body,
        _meta_date(ctx["date_raw"]),
    )


# ─────────────────────────────────────────────────────────────────────────────
# Placar de previsões
# ─────────────────────────────────────────────────────────────────────────────

_PERIODS = ("20", "60", "all")
_PERIOD_LABEL = {"20": "20 pregões", "60": "60 pregões", "all": "Todos"}


def _normalize_record(raw_record: Any, order: int) -> Dict[str, Any]:
    raw = raw_record if isinstance(raw_record, dict) else {}
    signal = _signal_info(raw.get("signal"))
    origin = _origin_info(raw.get("origin"))
    date_raw = _text(raw.get("date"))
    target_raw = _text(raw.get("target_date"))
    actual_close = _numeric(raw.get("actual_close"))
    actual_return = _numeric(raw.get("actual_return"))
    hit = _tri_bool(raw.get("hit"))
    in_range = _tri_bool(raw.get("in_range"))
    resolved = any(
        value is not None for value in (actual_close, actual_return, hit, in_range)
    )
    target_parsed = _parse_iso_date(target_raw)
    date_parsed = _parse_iso_date(date_raw)
    date_key = (
        target_parsed.isoformat()
        if target_parsed
        else date_parsed.isoformat()
        if date_parsed
        else ""
    )
    return {
        "raw": raw,
        "order": order,
        "model": _text(raw.get("model")) or "(não informado)",
        "version": _text(raw.get("version")) or "(não informado)",
        "origin": origin,
        "regime": _regime_of(raw),
        "date_raw": date_raw,
        "target_raw": target_raw,
        "date_parsed": date_parsed,
        "target_parsed": target_parsed,
        "signal": signal,
        "hit": hit,
        "in_range": in_range,
        "actual_close": actual_close,
        "actual_return": actual_return,
        "resolved": resolved,
        "sort_key": (date_key, order),
    }


def _last_error_text(resolved_records: List[Dict[str, Any]]) -> str:
    errors = []
    for rec in resolved_records:
        direction_error = rec["signal"]["key"] in ("alta", "queda") and rec["hit"] is False
        range_error = rec["in_range"] is False
        if direction_error or range_error:
            errors.append((rec, direction_error, range_error))
    if not errors:
        return "Nenhum erro registrado no recorte."
    rec, direction_error, range_error = max(errors, key=lambda item: item[0]["sort_key"])
    base = _fmt_date_display(rec["date_raw"]) if rec["date_raw"] else "data não informada"
    target = _fmt_date_display(rec["target_raw"]) if rec["target_raw"] else None
    when = f"{base} → {target}" if target else base
    kinds = []
    if direction_error:
        kinds.append("direção")
    if range_error:
        kinds.append("faixa")
    details = []
    if direction_error and rec["signal"]["key"] in ("alta", "queda"):
        details.append(f"sinal {rec['signal']['label'].lower()}")
    if rec["actual_return"] is not None:
        details.append(f"retorno {_fmt_pct_fraction(rec['actual_return'], 2, signed=True)}")
    if rec["in_range"] is True:
        details.append("dentro da faixa")
    elif rec["in_range"] is False:
        details.append("fora da faixa")
    if not details and rec["hit"] is False:
        details.append("erro direcional")
    suffix = f" ({'; '.join(details)})" if details else ""
    return f"{when}: erro de {' e '.join(kinds)}{suffix}."


def _summarize(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    resolved = [r for r in records if r["resolved"]]
    n_resolved = len(resolved)
    directional = [r for r in resolved if r["signal"]["key"] in ("alta", "queda")]
    abstentions = sum(1 for r in resolved if r["signal"]["key"] == "abstencao")
    no_signal = n_resolved - len(directional) - abstentions

    correct = sum(1 for r in directional if r["hit"] is True)
    wrong = sum(1 for r in directional if r["hit"] is False)
    correct_alta = sum(
        1
        for r in directional
        if r["signal"]["key"] == "alta" and r["hit"] is True
    )
    wrong_alta = sum(
        1
        for r in directional
        if r["signal"]["key"] == "alta" and r["hit"] is False
    )
    correct_queda = sum(
        1
        for r in directional
        if r["signal"]["key"] == "queda" and r["hit"] is True
    )
    wrong_queda = sum(
        1
        for r in directional
        if r["signal"]["key"] == "queda" and r["hit"] is False
    )
    total_alta = correct_alta + wrong_alta
    total_queda = correct_queda + wrong_queda

    range_evaluated = sum(1 for r in resolved if r["in_range"] is not None)
    range_true = sum(1 for r in resolved if r["in_range"] is True)
    range_false = sum(1 for r in resolved if r["in_range"] is False)

    returns = [r["actual_return"] for r in resolved if r["actual_return"] is not None]
    mae_pp = (
        sum(abs(value) for value in returns) / len(returns) * 100.0
        if returns
        else None
    )

    return {
        "n_resolved": n_resolved,
        "directional": len(directional),
        "abstentions": abstentions,
        "no_signal": no_signal,
        "correct": correct,
        "wrong": wrong,
        "hit_unknown": len(directional) - correct - wrong,
        "correct_alta": correct_alta,
        "wrong_alta": wrong_alta,
        "correct_queda": correct_queda,
        "wrong_queda": wrong_queda,
        "total_alta": total_alta,
        "total_queda": total_queda,
        "range_evaluated": range_evaluated,
        "range_true": range_true,
        "range_false": range_false,
        "mae_pp": mae_pp,
        "last_error": _last_error_text(resolved),
    }


def _window_records(resolved: List[Dict[str, Any]], period: str) -> List[Dict[str, Any]]:
    if period == "all":
        return list(resolved)
    size = int(period)
    return resolved[-size:] if size > 0 else []


def _window_dates(window: List[Dict[str, Any]]) -> str:
    if not window:
        return "Sem pregões encerrados"
    dated = [r for r in window if r["date_raw"] or r["target_raw"]]
    if not dated:
        return "Datas não informadas"
    first = dated[0]
    last = dated[-1]
    first_raw = first["date_raw"] or first["target_raw"]
    last_raw = last["date_raw"] or last["target_raw"]
    first_disp = _fmt_date_display(first_raw)
    last_disp = _fmt_date_display(last_raw)
    if first_disp == last_disp:
        return first_disp
    return f"{first_disp} → {last_disp}"


def _build_scoreboard_groups(records: Any) -> Tuple[List[Dict[str, Any]], List[str], int]:
    notes: List[str] = []
    if records is None:
        raw_records: List[Any] = []
    elif isinstance(records, (list, tuple)):
        raw_records = list(records)
    else:
        raw_records = [records]
        notes.append("A entrada de registros não era uma lista; foi lida como registro único.")

    normalized: List[Dict[str, Any]] = []
    non_dict = 0
    for index, raw in enumerate(raw_records):
        if not isinstance(raw, dict):
            non_dict += 1
            continue
        normalized.append(_normalize_record(raw, index))
    if non_dict:
        notes.append(
            f"{non_dict} item(ns) não eram dicionários e foram ignorados na contagem."
        )

    # Notas de qualidade: duplicidade de identidade/data e data-alvo não posterior.
    identity_dates: Dict[Tuple[str, str, str, str, str], int] = {}
    bad_targets = 0
    for rec in normalized:
        key = (
            rec["model"],
            rec["version"],
            rec["origin"]["key"],
            rec["origin"]["raw"],
            rec["date_raw"],
            rec["target_raw"],
        )
        identity_dates[key] = identity_dates.get(key, 0) + 1
        if (
            rec["date_parsed"]
            and rec["target_parsed"]
            and rec["target_parsed"] <= rec["date_parsed"]
        ):
            bad_targets += 1
    repeated = sum(count - 1 for count in identity_dates.values() if count > 1)
    if repeated:
        notes.append(
            f"{repeated} registro(s) repetem a mesma combinação de data-base, data-alvo, "
            "modelo, versão e origem; todos permanecem contabilizados no grupo."
        )
    if bad_targets:
        notes.append(
            f"{bad_targets} registro(s) têm data-alvo não posterior à data-base; "
            "permanecem visíveis com o alerta."
        )

    grouped: Dict[Tuple[str, str, str, str, str], List[Dict[str, Any]]] = {}
    for rec in normalized:
        key = (
            rec["model"],
            rec["version"],
            rec["origin"]["key"],
            rec["origin"]["label"],
            rec["regime"],
        )
        grouped.setdefault(key, []).append(rec)

    origin_order = {"live": 0, "late": 1, "pre_close": 2, "replay": 3, "unknown": 4}
    groups: List[Dict[str, Any]] = []
    for key, group_records in grouped.items():
        enriched = []
        for rec in group_records:
            enriched.append(rec)
        resolved = sorted(
            [r for r in enriched if r["resolved"]], key=lambda r: r["sort_key"]
        )
        pending = sum(1 for r in enriched if not r["resolved"])
        model, version, origin_key, origin_label, regime = key
        origin_info = {
            "key": origin_key,
            "label": origin_label,
            "css": _ORIGIN_INFO.get(origin_key, _ORIGIN_INFO["unknown"])["css"],
        }
        windows = {}
        for period in _PERIODS:
            window = _window_records(resolved, period)
            summary = _summarize(window)
            summary["dates"] = _window_dates(window)
            windows[period] = summary
        groups.append(
            {
                "model": model,
                "version": version,
                "origin": origin_info,
                "regime": regime,
                "pending": pending,
                "windows": windows,
                "sort": (
                    origin_order.get(origin_key, 9),
                    origin_key,
                    model.casefold(),
                    version.casefold(),
                    regime.casefold(),
                ),
            }
        )
    groups.sort(key=lambda g: g["sort"])
    return groups, notes, len(normalized)


def _ratio_cell(numerator: int, denominator: int, metric: str) -> str:
    return (
        f'<td class="num" data-metric="{_esc(metric)}">'
        f"{_esc(_fmt_ratio(numerator, denominator))}</td>"
    )


def _render_scoreboard_html(records: Any, forecast: Any) -> str:
    groups, notes, record_count = _build_scoreboard_groups(records)
    meta_ref: Optional[str] = None
    if isinstance(forecast, dict):
        meta_ref = _meta_date(forecast.get("date"))

    models = sorted({g["model"] for g in groups}, key=str.casefold)
    versions = sorted({g["version"] for g in groups}, key=str.casefold)
    origins_present = {}
    for g in groups:
        origins_present[g["origin"]["key"]] = g["origin"]["label"]
    origin_order = {"live": 0, "late": 1, "pre_close": 2, "replay": 3, "unknown": 4}
    origins = sorted(
        origins_present.items(), key=lambda item: (origin_order.get(item[0], 9), item[0])
    )
    regimes = sorted({g["regime"] for g in groups}, key=str.casefold)
    pending_total = sum(g["pending"] for g in groups)

    def select_html(label: str, key: str, all_label: str, options: List[Tuple[str, str]]) -> str:
        opts = [f'<option value="">{_esc(all_label)}</option>']
        for value, text in options:
            opts.append(f'<option value="{_esc(value)}">{_esc(text)}</option>')
        return (
            f'<div class="field"><label for="filter-{_esc(key)}">{_esc(label)}</label>'
            f'<select id="filter-{_esc(key)}" data-filter="{_esc(key)}">'
            + "".join(opts)
            + "</select></div>"
        )

    controls = (
        '<section class="controls" aria-label="Filtros do placar">'
        + select_html("Origem", "origin", "Todas (grupos separados)", origins)
        + select_html("Modelo", "model", "Todos os modelos", [(m, m) for m in models])
        + select_html("Versão", "version", "Todas as versões", [(v, v) for v in versions])
        + select_html("Regime", "regime", "Todos os regimes", [(r, r) for r in regimes])
        + '<div class="field"><span class="group-label" id="period-label">Janela (pregões encerrados)</span>'
        + '<div class="period-group" role="group" aria-labelledby="period-label">'
        + '<button type="button" class="period-btn" data-period-btn="20" aria-pressed="false">20 pregões</button>'
        + '<button type="button" class="period-btn" data-period-btn="60" aria-pressed="false">60 pregões</button>'
        + '<button type="button" class="period-btn" data-period-btn="all" aria-pressed="true">Todos</button>'
        + "</div></div></section>"
    )

    origin_legend = '<div class="legend">' + "".join(
        f'<span class="pill {_esc(info["css"])}">{_esc(info["label"])}</span>'
        for key, info in _ORIGIN_INFO.items()
        if any(g["origin"]["key"] == key for g in groups)
    ) + "</div>"

    multi_note = ""
    origin_count = len(origins_present)
    version_count = len(versions)
    if origin_count > 1 or version_count > 1:
        multi_note = (
            f'<p class="callout info" role="note">O arquivo contém {origin_count} origem(ns) '
            f"e {version_count} versão(ões). Cada combinação de modelo, versão, origem e "
            "regime aparece em linha própria e não é somada às demais.</p>"
        )

    notes_html = _warning_box(
        list(notes),
        "Notas de qualidade dos dados",
        "callout info",
    ) if notes else ""

    origin_descriptions = "".join(
        f'<li><span class="pill {_esc(_ORIGIN_INFO[key]["css"])}">'
        f'{_esc(_ORIGIN_INFO[key]["label"])}</span> {_esc(_ORIGIN_INFO[key]["description"])}</li>'
        for key, _ in origins
    )

    if not groups:
        empty_html = (
            '<p class="callout info" role="note">Nenhum registro disponível para o placar. '
            "Não há grupos, taxas ou erro recente a exibir.</p>"
        )
        table_html = empty_html
        controls_html = ""
    else:
        rows_html: List[str] = []
        for group_index, group in enumerate(groups):
            group_id = f"g{group_index}"
            for period in _PERIODS:
                summary = group["windows"][period]
                hidden_attr = "" if period == "all" else " hidden"
                n_res = summary["n_resolved"]
                side_up_errors = summary["wrong_alta"]
                side_down_errors = summary["wrong_queda"]
                row_classes = ["group-row"]
                if period == "20":
                    row_classes.append("group-start")
                rows_html.append(
                    f'<tr class="{" ".join(row_classes)}" data-period="{_esc(period)}" '
                    f'data-group="{_esc(group_id)}" '
                    f'data-origin="{_esc(group["origin"]["key"])}" '
                    f'data-model="{_esc(group["model"])}" '
                    f'data-version="{_esc(group["version"])}" '
                    f'data-regime="{_esc(group["regime"])}"{hidden_attr}>'
                    f'<td data-label="Modelo">{_esc(group["model"])}</td>'
                    f'<td data-label="Versão">{_esc(group["version"])}</td>'
                    f'<td data-label="Origem"><span class="pill {_esc(group["origin"]["css"])}">'
                    f'{_esc(group["origin"]["label"])}</span></td>'
                    f'<td data-label="Regime">{_esc(group["regime"])}</td>'
                    f'<td data-label="Janela">{_esc(_PERIOD_LABEL[period])}</td>'
                    f'<td class="dates" data-label="Datas">{_esc(summary["dates"])}</td>'
                    f'<td class="num" data-label="Encerrados" data-metric="resolved">{n_res}</td>'
                    f'<td class="num" data-label="Pendentes" data-metric="pending">{group["pending"]}</td>'
                    f'<td class="num" data-label="Abstenções" data-metric="abstentions">{summary["abstentions"]}</td>'
                    + _ratio_cell(summary["directional"], n_res, "signal_coverage")
                    + _ratio_cell(summary["correct"], summary["correct"] + summary["wrong"], "direction_accuracy")
                    + _ratio_cell(summary["correct_alta"], summary["total_alta"], "correct_up")
                    + _ratio_cell(side_up_errors, summary["total_alta"], "errors_up")
                    + _ratio_cell(summary["correct_queda"], summary["total_queda"], "correct_down")
                    + _ratio_cell(side_down_errors, summary["total_queda"], "errors_down")
                    + _ratio_cell(summary["range_true"], summary["range_evaluated"], "range_inside")
                    + _ratio_cell(summary["range_evaluated"], n_res, "range_coverage")
                    + f'<td class="num" data-label="Erro médio |retorno| (p.p.)" data-metric="mae_pp">'
                    f'{_esc(_fmt_num(summary["mae_pp"], 2) if summary["mae_pp"] is not None else "—")}</td>'
                    + f'<td class="last-error" data-label="Último erro">{_esc(summary["last_error"])}</td>'
                    + "</tr>"
                )
        table_html = (
            '<div class="table-wrap"><table class="scoreboard">'
            "<caption>Comparação por grupo independente (modelo, versão, origem e regime) e janela de pregões encerrados. "
            "Use os filtros para restringir; linhas de grupos diferentes não são somadas.</caption>"
            "<thead><tr>"
            '<th scope="col">Modelo</th><th scope="col">Versão</th><th scope="col">Origem</th>'
            '<th scope="col">Regime</th><th scope="col">Janela</th><th scope="col">Datas (D)</th>'
            '<th scope="col" class="num">Encerrados</th><th scope="col" class="num">Pendentes</th>'
            '<th scope="col" class="num">Abstenções</th>'
            '<th scope="col" class="num">Cobertura de sinal</th>'
            '<th scope="col" class="num">Acerto direcional</th>'
            '<th scope="col" class="num">Acertos prev. alta</th><th scope="col" class="num">Erros prev. alta</th>'
            '<th scope="col" class="num">Acertos prev. queda</th><th scope="col" class="num">Erros prev. queda</th>'
            '<th scope="col" class="num">Faixa dentro</th><th scope="col" class="num">Cobertura de faixa</th>'
            '<th scope="col" class="num">Erro médio |retorno| (p.p.)</th>'
            '<th scope="col">Último erro</th>'
            "</tr></thead><tbody>" + "".join(rows_html) + "</tbody></table></div>"
        )
        controls_html = (
            controls
            + '<p id="filter-status" class="section-note" role="status" aria-live="polite"></p>'
            + '<p id="empty-filter" class="callout info" role="note" hidden>Nenhum grupo corresponde aos filtros selecionados.</p>'
        )

    summary_inventory = (
        f"Arquivo com {record_count} registro(s) em {len(groups)} grupo(s) independente(s); "
        f"{pending_total} pendente(s) sem desfecho."
        if groups
        else ""
    )

    body = f"""
    <header class="page-header">
      <h1>Placar de previsões — BOVA11</h1>
      <p class="subtitle">Leitura por modelo, versão, origem e regime, com janelas de 20, 60 e todos os pregões encerrados. Sem indicação operacional.</p>
    </header>

    <p class="callout info" role="note">Cada linha combina apenas registros do mesmo modelo, versão, origem e regime. Reconstruções retrospectivas e emissões atrasadas ficam separadas das emissões ao vivo e não são somadas entre si. Abstenções permanecem no denominador da cobertura de sinal; pendências não entram nas taxas enquanto não houver desfecho.</p>
    {multi_note}
    {notes_html}
    {origin_legend}
    {f'<p class="section-note">{_esc(summary_inventory)}</p>' if summary_inventory else ''}
    {controls_html}
    {table_html}

    <details>
      <summary>Como ler as métricas e os grupos</summary>
      <ul>
        <li><strong>Grupos:</strong> modelo, versão, origem e regime nunca são combinados em uma mesma linha. O placar não promove modelos automaticamente.</li>
        <li><strong>Janela:</strong> 20 e 60 usam os últimos pregões encerrados do grupo, ordenados por data-alvo (ou data-base quando a data-alvo falta); “Todos” usa todo o histórico encerrado do grupo. Sem JavaScript, a página mostra a janela “Todos”.</li>
        <li><strong>Encerrados:</strong> registros com ao menos um campo de realização informado (fechamento, retorno, hit ou faixa).</li>
        <li><strong>Pendentes:</strong> registros sem realização; ficam fora das taxas e aparecem separados.</li>
        <li><strong>Cobertura de sinal:</strong> sinais direcionais (alta ou queda) divididos por registros encerrados; abstenções e sinais ausentes permanecem no denominador.</li>
        <li><strong>Acerto direcional:</strong> acertos divididos por acertos mais erros entre sinais direcionais; hit ausente não conta como acerto nem como erro.</li>
        <li><strong>Erros por lado:</strong> erros de direção separados entre previsões de alta e de queda, com o total de cada lado no denominador.</li>
        <li><strong>Faixa dentro:</strong> in_range verdadeiro dividido pelos registros com in_range avaliado. <strong>Cobertura de faixa:</strong> registros com in_range avaliado divididos pelos encerrados.</li>
        <li><strong>Erro médio |retorno|:</strong> média do valor absoluto de actual_return em pontos percentuais, apenas onde o retorno foi informado.</li>
        <li><strong>Regime:</strong> usa o campo regime informado ou o sinal numérico de gex; sem essa informação, permanece em “Regime não informado” sem mistura.</li>
        <li><strong>Datas:</strong> a coluna “Datas (D)” mostra o intervalo de datas-base encerradas do recorte; grupos diferentes podem cobrir intervalos diferentes e não são pareados entre si. O último erro usa a data-base e a data-alvo do registro.</li>
        <li><strong>Último erro:</strong> ocorrência mais recente de erro direcional ou de faixa no recorte, com data e valores informados.</li>
      </ul>
    </details>

    <details>
      <summary>Significado das origens</summary>
      <ul>{origin_descriptions}</ul>
    </details>

    <p class="section-note">Resultados históricos não garantem desempenho futuro. Acertos ou erros isolados não estabelecem causalidade nem validam uma relação preditiva.</p>

    <footer class="footer-links">
      <p><a href="bova11_next.html">Abrir leitura do próximo pregão</a></p>
    </footer>
    """
    return _page_shell(
        "Placar de previsões · BOVA11",
        body,
        meta_ref,
        extra_js=_FILTER_JS if groups else "",
    )


# ─────────────────────────────────────────────────────────────────────────────
# API pública
# ─────────────────────────────────────────────────────────────────────────────


def render_views(output_dir: Any, forecast: Dict[str, Any], records: List[Dict[str, Any]]) -> Dict[str, str]:
    """Grava ``bova11_next.html`` e ``bova11_scoreboard.html`` em ``output_dir``.

    Parameters
    ----------
    output_dir:
        Diretório de saída (criado se necessário).
    forecast:
        Registro do próximo pregão. Campos ausentes ou inválidos são exibidos
        como indisponíveis, sem preenchimento automático.
    records:
        Histórico de registros para o placar. Pode ser lista vazia; origens,
        versões, modelos, regimes e datas são separados em grupos.

    Returns
    -------
    dict
        Caminhos absolutos (como texto) dos dois arquivos gravados.
    """
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)

    next_html = _render_next_html(forecast)
    scoreboard_html = _render_scoreboard_html(records, forecast)

    next_path = destination / "bova11_next.html"
    scoreboard_path = destination / "bova11_scoreboard.html"
    next_path.write_text(next_html, encoding="utf-8")
    scoreboard_path.write_text(scoreboard_html, encoding="utf-8")
    return {"next": str(next_path), "scoreboard": str(scoreboard_path)}
