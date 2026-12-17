# BOVA11 Dashboard — Automação e operação

Esta página descreve os scripts automáticos de Rankings, GEX e Insights e o fluxo diário de execução local. O roteiro de evolução, os critérios de revisão e as prioridades da auditoria ficam em [docs/evolucao/README.md](evolucao/README.md); a origem está na [auditoria de 17/12/2026](auditoria_bova11_2026-12-17.md) e a validação integrada em [docs/evolucao/13.md](evolucao/13.md).

**Operação sem publicação:** rodar scripts, gerar HTMLs e validar localmente **não publica** no GitHub Pages. A publicação é uma etapa explícita e separada do runner, após confirmação, poda de `output/` e commit na `gh-pages`. Em testes, use cópia temporária do workspace com `output/` próprio e recuse publicar.

## Arquivos principais

| Arquivo | Descrição |
|---|---|
| `bova11_runner.py` | Ponto de entrada recomendado: detecta D-1/D, coleta spots, roda os módulos, gera `output/index.html` e pergunta se deve publicar |
| `scripts/bova11_auto.py` | Gera Rankings + GEX no `output/` (execução individual) |
| `scripts/bova11_insights_auto.py` | Gera Insights narrativos no `output/` (execução individual) |
| `scripts/bova11_validate_site.py` | Validação local somente leitura do site gerado (índice, 15 módulos, arquivos e data por metadado) |
| `scripts/bova11_prune_site.py` | Poda o site antes da publicação (últimas 5 sessões por série) |

Os módulos leem de `data/` e gravam em `output/`; não é mais necessário copiar scripts nem CSVs para a raiz do projeto.

## Como usar

### Fluxo recomendado

```bash
python3 bova11_runner.py
```

O runner pede os spots e a faixa de strike do histórico, executa os módulos em sequência e pergunta se deve publicar. Para validar o site gerado sem publicar:

```bash
python3 scripts/bova11_validate_site.py --output output --ref-date 2026-12-16
```

### Rodar apenas os scripts automáticos

Cada script é independente, solicita apenas o spot price e grava em `output/`:

```bash
# Gerar Rankings + GEX
python3 scripts/bova11_auto.py

# Gerar Insights (em outro terminal ou após o primeiro)
python3 scripts/bova11_insights_auto.py
```

Cada script:
1. detecta automaticamente as datas D-1 e D pelos CSVs em `data/`;
2. pede o spot price do BOVA11;
3. gera seu HTML em `output/`.

## Organização dos arquivos CSV

Coloque os arquivos em `data/`. O padrão principal usa espaços:

```
venc 20 fev Mensal fechamento (13fev).csv
venc 20 fev Mensal fechamento (13fev Volume).csv
venc 20 fev Mensal fechamento (12fev).csv
venc 20 fev Mensal fechamento (12fev Volume).csv
```

O padrão legado com underscores também é reconhecido pelo descobrimento de datas:

```
venc_20_fev_Mensal_fechamento__13fev_.csv
venc_20_fev_Mensal_fechamento__13fev_Volume_.csv
venc_20_fev_Mensal_fechamento__12fev_.csv
venc_20_fev_Mensal_fechamento__12fev_Volume_.csv
```

Arquivos fora do padrão esperado geram aviso. O sufixo `pos` (pós-mercado) é normalizado. Para a evolução, a referência canônica é por data ISO com cobertura explícita; não invente datas, quantidades ou horários ausentes.

## Como funciona a detecção automática

Os scripts detectam as datas com base na **data de modificação** dos arquivos:

1. encontram os arquivos `*fechamento*` em `data/`;
2. extraem as tags de data (ex.: `12fev`, `13fev`);
3. ordenam por data de modificação (mais antigo = D-1, mais novo = D);
4. usam as duas datas mais recentes para comparação.

> **Nota:** se houver apenas uma data, o script roda em modo "snapshot" (apenas D, sem comparação D-1). O runner também protege contra mistura de datas e cobertura incompleta; falhas devem apontar a última referência válida de cada aba.

## Configuração dos scripts automáticos

### VENC_DATES (legado, cálculo de DTE)

Em `scripts/bova11_insights_auto.py`, o dicionário `VENC_DATES` manual é legado. A integração atual usa o inventário de vencimentos e o ano de referência derivados dos dados; ao rodar individualmente com dados antigos, confira o mapeamento:

```python
VENC_DATES = {
    "13 fev W2":     "2025-02-13",
    "20 fev Mensal": "2025-02-20",
    "27 fev W4":     "2025-02-27",
    # Adicione novos vencimentos conforme necessário
}
```

### Outros ajustes

Se necessário ao rodar módulos isolados, ajuste:

```python
ANO = "2025"           # Ano de referência
GEX_STRIKE_MIN = 160   # Strike mínimo para análise GEX
GEX_STRIKE_MAX = 200   # Strike máximo para análise GEX
```

Esses valores não substituem a data-base ISO coerente entre todos os módulos; a integração do runner é responsável por repassá-la.

## Saída gerada

Após executar ambos os scripts automáticos, você terá 3 arquivos HTML em `output/` (o módulo de Rankings também gera GEX):

```
bova11_rankings_pro_<TAG_D1>_vs_<TAG_D>.html   # Rankings e tabelas
bova11_gex_pro_<TAG_D1>_vs_<TAG_D>.html        # Análise GEX
bova11_insights_<TAG_D1>_vs_<TAG_D>.html       # Insights narrativos
```

Abra `output/index.html` (fluxo completo do runner) ou um arquivo no navegador para visualizar. O índice evoluído deve listar 15 páginas, incluindo `bova11_next.html` e `bova11_scoreboard.html`.

## Fluxo diário

1. **Baixe os arquivos CSV** do dia da B3 e coloque em `data/`.
2. **Rode o runner** (`python3 bova11_runner.py`) e informe os spots; ou execute os scripts automáticos individualmente.
3. **Valide localmente** sem publicar (`scripts/bova11_validate_site.py --output output --ref-date <D>`).
4. **Revise** cobertura, datas e unidades; confira se o site não mistura datas.
5. **Publique apenas se decidir** — responder sim no runner é a ação explícita que poda, commita e envia para `gh-pages`.

### Dados, simulação e cautela

- **Dados adicionais:** os CSVs não identificam posição líquida de dealers, agressor, corretora, ordem de toque ou P&L realizável; faltam também histórico intradiário, calendário, cadastro de instrumentos, horário de captura, unidade confirmada das gregas e quantidade negociada. Explicite fontes ausentes e não invente valores.
- **Simulação não é emissão:** reconstruções do placar/auditoria são simulações retrospectivas, não previsões publicadas antes da abertura. Separe reconstrução, pendência e emissão real com horário de corte e versão.
- **Cálculos:** desconhecido permanece nulo; zero observado é válido; totais parciais precisam de cobertura explícita; GEX estático e modelado não se substituem; unidades e qualidade da IV devem ser declaradas. Conteúdo para estudo, não recomendação de investimento.

## Dúvidas

**Q: E se eu quiser usar uma data específica em vez da auto-detecção?**
A: Use o runner ou `scripts/bova11_validate_site.py` para validar a data-base; módulos individuais aceitam `--ref-date AAAA-MM-DD` quando aplicável. Não edite o HTML gerado em `output/`.

**Q: Posso rodar sem ter os arquivos do dia anterior (D-1)?**
A: Sim. O script detecta automaticamente e roda em modo snapshot se só houver uma data; o resumo deve deixar claro que não há comparação D-1.

**Q: O que acontece se houver mais de 2 datas?**
A: O script usa as duas mais recentes por data de modificação para D-1 e D. Para diagnóstico, confirme a data-base ISO e a cobertura antes de interpretar o resultado.

**Q: O validador garante que os números estão certos?**
A: Não. Ele confere estrutura, módulos, arquivos e data **apenas quando há metadado explícito**; cálculos, origem dos dados e JavaScript não são validados. Veja [docs/evolucao/13.md](evolucao/13.md).
