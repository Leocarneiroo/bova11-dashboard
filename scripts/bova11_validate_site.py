#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Validador estrutural independente do site gerado do BOVA11.

Uso:
  python3 scripts/bova11_validate_site.py --output output --ref-date 2026-12-16

O validador é somente leitura e não publica, não commita e não altera o site.
Ele confere:
  * a existência de ``index.html`` e de ``const MODULES = [...];``;
  * a lista com exatamente 15 módulos, incluindo ``bova11_next.html`` e
    ``bova11_scoreboard.html``, sem duplicatas ou caminhos inseguros;
  * a existência dos HTMLs de módulos e dos recursos locais referenciados;
  * a data de referência apenas nos arquivos que trazem metadado explícito
    (``<meta name="bova11-ref-date" content="AAAA-MM-DD">`` ou atributos
    ``data-ref-date``/``data-reference-date``/``data-bova11-ref-date``).

Arquivos sem metadado de data são relatados como não verificados: o validador
não infere data por título, nome de arquivo ou texto visível. Ele também não
executa JavaScript nem valida cálculos, origem de dados ou conteúdo numérico.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

EXPECTED_MODULE_COUNT = 15
REQUIRED_MODULES = ("bova11_next.html", "bova11_scoreboard.html")

DATE_META_NAMES = {
    "bova11-ref-date",
    "bova11:ref-date",
    "ref-date",
    "reference-date",
    "bova11-reference-date",
}
DATE_ATTR_NAMES = {
    "data-ref-date",
    "data-reference-date",
    "data-bova11-ref-date",
}
_DATE_VALUE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[T ].*)?$")

_ASSET_ATTRS = {
    "script": ("src",),
    "link": ("href",),
    "img": ("src",),
    "iframe": ("src",),
    "source": ("src",),
}


@dataclass
class ValidationResult:
    output: Path
    ref_date: str
    errors: list[str] = field(default_factory=list)
    modules: list[str] = field(default_factory=list)
    date_validated: list[str] = field(default_factory=list)
    date_unverified: list[str] = field(default_factory=list)
    assets_checked: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors


class _HTMLInspector(HTMLParser):
    """Coleta metadados de data e recursos locais declarados no HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.date_metadata: list[tuple[str, str]] = []
        self.assets: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {name.lower(): (value or "") for name, value in attrs}

        for name, value in attr_map.items():
            if name in DATE_ATTR_NAMES:
                self.date_metadata.append((f"<{tag} {name}>", value.strip()))

        if tag == "meta":
            name = (attr_map.get("name") or attr_map.get("property") or "").strip().lower()
            if name in DATE_META_NAMES or name.endswith(("ref-date", "reference-date")):
                self.date_metadata.append((f'<meta name="{name}">', attr_map.get("content", "").strip()))

        for attr in _ASSET_ATTRS.get(tag, ()):
            value = attr_map.get(attr, "").strip()
            if value:
                self.assets.append((f"<{tag} {attr}>", value))


def _parse_ref_date(ref_date: str) -> str:
    if not isinstance(ref_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", ref_date):
        raise ValueError("data de referência deve estar no formato ISO AAAA-MM-DD")
    try:
        date.fromisoformat(ref_date)
    except ValueError as exc:
        raise ValueError(f"data de referência inválida: {ref_date}") from exc
    return ref_date


def extract_modules(index_html: str) -> list[dict]:
    """Extrai o JSON de ``const MODULES = ...;`` do index, sem executar JS."""
    match = re.search(r"const\s+MODULES\s*=\s*", index_html)
    if not match:
        raise ValueError("const MODULES = ...; não encontrado em index.html")
    try:
        modules, _ = json.JSONDecoder().raw_decode(index_html, match.end())
    except json.JSONDecodeError as exc:
        raise ValueError(f"const MODULES contém JSON inválido: {exc.msg}") from exc
    if not isinstance(modules, list):
        raise ValueError("const MODULES deve ser uma lista")
    return modules


def _metadata_dates(inspector: _HTMLInspector, filename: str, ref_date: str, result: ValidationResult) -> None:
    if not inspector.date_metadata:
        result.date_unverified.append(filename)
        return

    seen_any = False
    for label, raw_value in inspector.date_metadata:
        match = _DATE_VALUE_RE.match(raw_value)
        if not match:
            result.errors.append(
                f"{filename}: metadado de data {label} inválido ({raw_value!r}); esperado AAAA-MM-DD"
            )
            continue
        try:
            parsed = date.fromisoformat(match.group(1)).isoformat()
        except ValueError:
            result.errors.append(
                f"{filename}: metadado de data {label} contém data inexistente ({raw_value!r})"
            )
            continue
        seen_any = True
        if parsed != ref_date:
            result.errors.append(
                f"{filename}: metadado de data {label} indica {parsed}, divergente de --ref-date {ref_date}"
            )

    if seen_any:
        result.date_validated.append(filename)
    else:
        result.date_unverified.append(filename)


def _check_assets(
    inspector: _HTMLInspector,
    filename: str,
    root: Path,
    result: ValidationResult,
    checked: set[tuple[str, str]],
) -> None:
    for label, reference in inspector.assets:
        stripped = reference.strip()
        lowered = stripped.lower()
        if not stripped or stripped.startswith("#"):
            continue
        if lowered.startswith(("data:", "mailto:", "javascript:", "tel:", "blob:")):
            continue
        parsed = urlsplit(stripped)
        if parsed.scheme or parsed.netloc or stripped.startswith("//"):
            continue

        path_text = unquote(parsed.path)
        if not path_text:
            continue
        relative = path_text.lstrip("/")
        candidate = (root / relative).resolve()
        key = (filename, relative)
        if key in checked:
            continue
        checked.add(key)
        result.assets_checked += 1
        try:
            candidate.relative_to(root)
        except ValueError:
            result.errors.append(
                f"{filename}: referência local fora do diretório do site em {label}: {reference!r}"
            )
            continue
        if not candidate.is_file():
            result.errors.append(
                f"{filename}: recurso local ausente em {label}: {relative!r}"
            )


def _validate_module_file_name(filename: str, result: ValidationResult, index_name: str = "index.html") -> bool:
    if not isinstance(filename, str) or not filename.strip():
        result.errors.append(f"{index_name}: módulo sem campo 'file' válido")
        return False
    if filename != filename.strip():
        result.errors.append(f"{index_name}: nome de módulo com espaços nas bordas: {filename!r}")
        return False
    if "\\" in filename or filename.startswith("/"):
        result.errors.append(f"{index_name}: caminho de módulo não permitido: {filename!r}")
        return False
    parts = Path(filename).parts
    if ".." in parts or any(part in ("", ".") for part in parts):
        result.errors.append(f"{index_name}: caminho de módulo inseguro: {filename!r}")
        return False
    if not filename.lower().endswith(".html"):
        result.errors.append(f"{index_name}: módulo não aponta para HTML: {filename!r}")
        return False
    return True


def validate_site(output_dir: str | Path, ref_date: str) -> ValidationResult:
    """Valida o site local gerado e retorna erros e escopos verificados."""
    ref_date = _parse_ref_date(ref_date)
    root = Path(output_dir)
    result = ValidationResult(output=root, ref_date=ref_date)

    if not root.is_dir():
        result.errors.append(f"diretório de saída não encontrado: {root}")
        return result
    root = root.resolve()
    result.output = root

    index_path = root / "index.html"
    if not index_path.is_file():
        result.errors.append("index.html não encontrado no diretório de saída")
        return result
    try:
        index_html = index_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        result.errors.append(f"index.html não pôde ser lido como UTF-8: {exc}")
        return result
    if not index_html.strip():
        result.errors.append("index.html está vazio")
        return result

    module_entries: list[dict] = []
    try:
        module_entries = extract_modules(index_html)
    except ValueError as exc:
        result.errors.append(str(exc))

    seen_files: set[str] = set()
    module_files: list[str] = []
    if module_entries:
        if len(module_entries) != EXPECTED_MODULE_COUNT:
            result.errors.append(
                f"const MODULES contém {len(module_entries)} módulo(s); esperado exatamente {EXPECTED_MODULE_COUNT}"
            )
        for index, module in enumerate(module_entries, start=1):
            if not isinstance(module, dict):
                result.errors.append(f"const MODULES: entrada {index} não é um objeto")
                continue
            filename = module.get("file")
            if not _validate_module_file_name(filename, result, "const MODULES"):
                continue
            if not (root / filename).resolve().is_relative_to(root):
                result.errors.append(f"Módulo fora da pasta do site: {filename}")
                continue
            if filename in seen_files:
                result.errors.append(f"const MODULES: arquivo repetido: {filename}")
                continue
            seen_files.add(filename)
            module_files.append(filename)
            target = root / filename
            if not target.is_file():
                result.errors.append(f"módulo listado no index não existe: {filename}")
            else:
                try:
                    if target.stat().st_size == 0:
                        result.errors.append(f"módulo listado no index está vazio: {filename}")
                except OSError as exc:
                    result.errors.append(f"módulo listado no index não pôde ser lido: {filename} ({exc})")

        missing_required = [name for name in REQUIRED_MODULES if name not in seen_files]
        if missing_required:
            result.errors.append(
                "const MODULES não inclui módulo(s) obrigatório(s): " + ", ".join(missing_required)
            )

    result.modules = module_files

    checked_assets: set[tuple[str, str]] = set()
    files_to_inspect = [("index.html", index_html)]
    for filename in module_files:
        target = root / filename
        if not target.is_file():
            continue
        try:
            files_to_inspect.append((filename, target.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError) as exc:
            result.errors.append(f"{filename}: não pôde ser lido como UTF-8: {exc}")

    for filename, html_text in files_to_inspect:
        inspector = _HTMLInspector()
        try:
            inspector.feed(html_text)
            inspector.close()
        except Exception as exc:
            result.errors.append(f"{filename}: HTML não pôde ser analisado ({exc})")
            continue

        _metadata_dates(inspector, filename, ref_date, result)
        _check_assets(inspector, filename, root, result, checked_assets)

    return result


def format_report(result: ValidationResult) -> str:
    lines = [
        f"Site: {result.output}",
        f"Data de referência: {result.ref_date}",
        f"Módulos em MODULES: {len(result.modules)}/{EXPECTED_MODULE_COUNT}",
    ]
    if result.date_validated:
        lines.append(
            "Data conferida por metadado explícito: "
            + ", ".join(result.date_validated)
        )
    if result.date_unverified:
        lines.append(
            "Data não verificada (sem metadado explícito): "
            + ", ".join(result.date_unverified)
        )
    lines.append(
        "Escopo: estrutura local, presença de módulos/recursos e metadados de data; "
        "não valida cálculos, origem dos dados, JavaScript em execução nem publicação."
    )
    if result.errors:
        lines.append(f"FALHA: {len(result.errors)} erro(s) encontrado(s).")
        lines.extend(f"ERRO: {error}" for error in result.errors)
    else:
        lines.append(
            f"RESULTADO: estrutura local válida ({result.assets_checked} referência(s) local(is) conferida(s))."
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Valida a estrutura do site BOVA11 gerado (somente leitura, sem publicação). "
            "Confere index.html, const MODULES com 15 módulos, arquivos e data quando há metadado explícito."
        )
    )
    parser.add_argument("--output", required=True, help="Diretório do site gerado (ex.: output)")
    parser.add_argument(
        "--ref-date",
        required=True,
        help="Data de referência ISO AAAA-MM-DD (ex.: 2026-12-16)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = validate_site(args.output, args.ref_date)
    except ValueError as exc:
        parser.error(str(exc))
    print(format_report(result))
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
