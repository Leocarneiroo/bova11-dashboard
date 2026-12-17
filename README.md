# BOVA11 Options Dashboard

Sistema em Python que lê os CSVs diários de opções da B3 e gera o dashboard quantitativo do BOVA11 — OI, GEX, Max Pain, skew, convexidade (Gamma/Vanna/Charm), trade score, fluxo e perfis estruturais por strike.

**Site publicado:** https://leocarneiroo.github.io/bova11-dashboard/

> **Evolução e auditoria:** o roteiro de melhorias, os critérios de revisão por frente e os limites conhecidos estão em [docs/evolucao/README.md](docs/evolucao/README.md), com origem na [auditoria de 17/12/2026](docs/auditoria_bova11_2026-12-17.md). A frente de integração e o roteiro de validação local estão em [docs/evolucao/13.md](docs/evolucao/13.md). A documentação dos scripts automáticos legados está em [docs/README_AUTO.md](docs/README_AUTO.md).

## Estrutura

Branches permanentes do projeto

| Branch | Conteúdo |
|---|---|
| `main` | código (`bova11_runner.py`, `scripts/`, `tests/`, `docs/`), dados de mercado (`data/`) e histórico acumulado (`history/`) |
| `gh-pages` | apenas o site gerado (HTML/CSS/JS), podado para as últimas sessões |

O `output/` local é um worktree da `gh-pages`: o runner gera ali e publica com `git push origin gh-pages`. O site é montado pelo workflow `Publish dashboard`, que valida o limite de 1 GB do GitHub Pages.

```
bova11_runner.py            ponto de entrada
scripts/                    12 módulos de análise + shared/helper + validador e poda
tests/                      suíte de testes
data/                       CSVs diários da B3 (entrada)
history/                    JSONs acumulados (não apagar)
docs/                       documentação, auditorias e frentes de evolução
```

O índice reúne 15 páginas em seis áreas. Após os módulos diários, o runner grava os preços do ETF em `history/prices/`, reconstrói o estudo temporal e gera Próximo pregão e Placar. As emissões e realizações ficam em `history/bova11_forecasts.jsonl`. Preserve esse arquivo. A ausência de dados pode levar à abstenção.

## Como rodar

```bash
python3 bova11_runner.py
```

O runner detecta as datas D-1 e D pelos CSVs em `data/`, pede os spots, roda os módulos em sequência, gera o `index.html` e pergunta se deve publicar no Pages.

**Operação sem publicação:** gerar os arquivos localmente e rodar validações **não publica**. A publicação só ocorre após confirmação explícita no runner, poda da `output/` e commit na `gh-pages`. Para testes integrados, rode em cópia temporária do workspace, com `output/` próprio, respondendo **não** à publicação; não edite `output/`, `history/` nem faça `git push` durante a validação. O validador `scripts/bova11_validate_site.py` é somente leitura.

### Validação local do site

```bash
python3 scripts/bova11_validate_site.py --output output --ref-date 2026-12-16
# ou, com o ambiente virtual do repositório:
.venv/bin/python scripts/bova11_validate_site.py --output output --ref-date 2026-12-16
```

O utilitário confere `index.html`, `const MODULES = [...];`, os 15 módulos (incluindo os dois novos), a existência dos HTMLs e recursos locais referenciados e a data apenas em arquivos que tenham metadado explícito. Arquivos sem metadado são listados como **data não verificada**. Ele não valida cálculos, origem dos dados, JavaScript em execução nem publicação. Detalhes e roteiro em [docs/evolucao/13.md](docs/evolucao/13.md).

### Planilha complementar de opções

Para usar o XLSX de cotações no fechamento, instale `openpyxl` no Python do
runner e salve o arquivo local como `data/bova11_options_AAAA-MM-DD.xlsx`,
com a data do pregão (por exemplo, `bova11_options_2026-11-30.xlsx`).

```bash
python3 -m pip install 'openpyxl>=3.1,<4'
```

O cruzamento usa ticker, vencimento, lado e strike. Último preço e IV são
preenchidos quando ausentes nos CSVs e o último negócio na planilha é do mesmo
pregão. A Chain OI Changes mostra data do último negócio, fonte da IV e volume
financeiro do XLSX quando compatível com o arredondamento do CSV. Fluxo
identificado como antigo fica indisponível em D. Negócios exclusivos do XLSX
aparecem na Chain com OI ausente. Os cálculos de exposição usam o universo dos
CSVs. Sem planilha da sessão, o runner usa os CSVs normalmente.

Módulo individual:

```bash
python3 scripts/bova11_max_pain.py
```

## Dados, simulação e cautela nos cálculos

- **Dados adicionais:** os CSVs atuais não identificam posição líquida de dealers, agressor, corretora, ordem de toque nem P&L realizável. A auditoria também aponta ausência de série versionada de abertura/máxima/mínima/fechamento, calendário, cadastro de instrumentos, horário de captura, unidade confirmada das gregas e quantidade negociada. Fontes externas que faltarem devem ser explicitadas; não inventar quantidade negociada, horário de captura, participantes, preços de execução ou unidades não confirmadas. Ver [dados adicionais prioritários](docs/auditoria_bova11_2026-12-17.md).
- **Simulação não é emissão:** resultados reconstruídos do placar e da auditoria são simulações retrospectivas e nunca contam como previsões publicadas antes da abertura. O placar deve separar reconstruções, pendências e emissões reais, com horário de corte, versão e registro imutável.
- **Cautela nos cálculos:** valores desconhecidos permanecem nulos e zero observado é válido; totais parciais exigem cobertura explícita; GEX estático e perfis modelados não se preenchem mutuamente; flip depende de troca de sinal e cobertura; unidades de delta/vanna/vega/theta precisam estar declaradas. Nada no painel é recomendação automática de investimento.

## Testes

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
```

## Publicação

Cada execução publicada:

1. poda `output/` (últimas 5 sessões por série, sem `_debug_*`);
2. commita na `gh-pages`;
3. o workflow valida o tamanho e faz o deploy.

## Aviso

Conteúdo para estudo e análise. Não é recomendação de investimento.
