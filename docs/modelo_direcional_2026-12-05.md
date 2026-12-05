# O que prevê a direção do BOVA11 no pregão seguinte

Gerado em 05/12/2026 13:45 · base: `history/bova11_features_2026.csv` (148 sessões). Features construídas das cadeias de opções em `data/` + fechamentos do `BOVA11.SA`.

Reproduzir:

```bash
.venv/bin/python scripts/bova11_feature_build.py --rebuild
.venv/bin/python scripts/bova11_signal_scan.py
```

## 1. A armadilha da taxa-base

No período, **58.1% dos pregões caíram** e o ETF caiu 17.7% no acumulado. Qualquer regra enviesada para a baixa acerta ~58% sem saber nada:

| Estratégia cega | Acertos | P&L acumulado | Ops/mês |
|---|---:|---:|---:|
| Sempre short | 58.1% | +17.7% | 21 |
| Sempre long | 41.9% | -17.7% | 21 |

Regra de leitura usada em todo o relatório: acurácia só é notícia quando supera 58%, e P&L só é notícia quando supera o sempre-short.

## 2. Features construídas

| Bloco | Features |
|---|---|
| Exposições | `gex`, `dex`, `vex`, `tex` (soma ponderada por OI, todos os vencimentos), `front_gex` |
| Posicionamento | `oi_total`, `pcr_oi`, `pcr_vol`, `oi_concentration`, `d_oi_total`, `top_oi_strike`, `dist_top_oi` |
| Volatilidade | `iv_atm`, `iv_mean`, `skew_atm`, `skew_atm_2`, `front_iv`, `front_skew`, `term_slope`, `spread_atm` |
| Ranges alternativos | `iv_/skew_` 140–180, 148–188, spot ±5%, spot ±10%, ATM ±2 strikes |
| Preço | `ret_1d/5d/20d`, `rv_5d/20d`, `dist_ma5/20`, `rsi_14`, `gap`, `range_intraday`, `vol_ratio` |
| Max pain | `max_pain`, `dist_mp`, `front_mp`, `front_dist_mp` |

## 3. Varredura univariada

Teste: quando a feature está no **terço superior** do período, apostar na direção do sinal da correlação (rho negativo → queda). `Acerto` conta só os dias do terço superior; `ops/mês` é a frequência equivalente.

| Feature | n | rho | p | Direção | Acerto | 1ª metade | 2ª metade | ops/mês |
|---|---:|---:|---:|---|---:|---:|---:|---:|
| `front_iv` | 146 | +0.180 | 0.03 | alta | 56.2% | 68.0% | 45.8% | 6.9 |
| `front_call_atm` | 146 | +0.164 | 0.05 | alta | 52.1% | 64.0% | 41.7% | 6.9 |
| `vex` | 148 | -0.164 | 0.05 | queda | 69.4% | 68.0% | 72.0% | 7.0 |
| `iv_atm` | 146 | +0.153 | 0.06 | alta | 54.2% | 68.0% | 41.7% | 6.9 |
| `oi_total` | 148 | -0.144 | 0.08 | queda | 59.2% | 60.0% | 64.0% | 7.0 |
| `front_put_atm` | 146 | +0.139 | 0.09 | alta | 54.2% | 64.0% | 41.7% | 6.9 |
| `iv_pm5pct` | 146 | +0.131 | 0.11 | alta | 50.0% | 64.0% | 37.5% | 6.9 |
| `front_T` | 148 | +0.130 | 0.12 | alta | 52.0% | 60.0% | 39.5% | 7.1 |
| `front_oi` | 148 | -0.125 | 0.13 | queda | 65.3% | 64.0% | 64.0% | 7.0 |
| `iv_pm10pct` | 146 | +0.118 | 0.15 | alta | 52.1% | 64.0% | 37.5% | 6.9 |
| `dist_ma5` | 147 | +0.118 | 0.15 | alta | 46.9% | 48.0% | 45.8% | 7.0 |
| `iv_148_188` | 144 | +0.117 | 0.16 | alta | 50.0% | 60.0% | 60.9% | 7.0 |
| `n_exp` | 148 | -0.112 | 0.17 | queda | 59.1% | — | 63.2% | 19.4 |
| `oi_concentration` | 148 | +0.112 | 0.17 | alta | 51.0% | 64.0% | 60.0% | 7.0 |
| `tex` | 148 | +0.112 | 0.18 | alta | 44.9% | 56.0% | 48.0% | 7.0 |
| `dist_top_oi` | 148 | +0.106 | 0.20 | alta | 46.9% | 52.0% | 64.0% | 7.0 |
| `range_intraday` | 148 | +0.105 | 0.20 | alta | 44.9% | 52.0% | 36.0% | 7.0 |
| `d_skew_atm` | 145 | +0.101 | 0.23 | alta | 47.9% | 48.0% | 50.0% | 7.0 |
| `front_dist_mp` | 146 | +0.098 | 0.24 | alta | 47.9% | 60.0% | 37.5% | 6.9 |
| `iv_140_180` | 142 | +0.095 | 0.26 | alta | 53.2% | 64.0% | 60.9% | 7.0 |

Foram testadas 55 features; a melhor correlação é 0.180 (p=0.03) e nenhuma sobrevive a uma correção para múltiplos testes. As que têm acurácia alta no terço forte (vex, front_oi, oi_total) são todas proxies do **mesmo regime calmo** — não são sinais independentes.

## 4. Teste de ranges

| Medida | Range | n | rho | p | Acerto terço forte | 1ª metade | 2ª metade |
|---|---|---:|---:|---:|---:|---:|---:|
| SKEW | 140–180 | 142 | -0.069 | 0.42 | 68.1% | 62.5% | 78.3% |
| SKEW | 148–188 | 144 | -0.085 | 0.31 | 64.6% | 64.0% | 73.9% |
| SKEW | spot ±5% | 146 | -0.015 | 0.86 | 64.6% | 60.0% | 29.2% |
| SKEW | spot ±10% | 146 | -0.005 | 0.95 | 60.4% | 56.0% | 33.3% |
| SKEW | ATM | 146 | +0.030 | 0.72 | 43.8% | 56.0% | 62.5% |
| SKEW | ATM ±2 strikes | 146 | -0.019 | 0.82 | 62.5% | 40.0% | 70.8% |
| IV | 140–180 | 142 | +0.095 | 0.26 | 53.2% | 66.7% | 39.1% |
| IV | 148–188 | 144 | +0.117 | 0.16 | 50.0% | 60.0% | 60.9% |
| IV | spot ±5% | 146 | +0.131 | 0.11 | 50.0% | 64.0% | 37.5% |
| IV | spot ±10% | 146 | +0.118 | 0.15 | 52.1% | 64.0% | 37.5% |
| IV | ATM | 146 | +0.153 | 0.06 | 54.2% | 68.0% | 41.7% |

O skew tem o sinal previsto (put caro → queda) em todos os ranges, mas fraco: rho entre −0,09 e +0,03. No terço superior do skew 140–180 a queda ocorre em ~68% dos dias seguintes, com ~7 operações/mês. O ATM puro é o pior recorte — ruído de cotação, como já aparecia no backtest anterior.

## 5. O achado que se sustenta: GEX × magnitude

| Regime | Dias | \|ret seg\| médio | 1ª metade | 2ª metade |
|---|---:|---:|---:|---:|
| GEX > 0 | 72 | 0.87% | 0.69% | 1.06% |
| GEX < 0 | 76 | 1.25% | 1.19% | 1.31% |

GEX negativo → o pregão seguinte se move ~43% mais, e o padrão se repete nas duas metades. Não diz a direção, mas diz **quando o mercado tende a andar** — o único sinal do banco com estabilidade nas duas metades.

## 6. Modelo combinado (walk-forward)

Regressão logística com 39 features, treino expansível (60 dias iniciais, retreino a cada 15), padronização dentro de cada janela. Cada previsão usa só o que existia até o dia anterior.

| Corte de convicção | Operações | ops/mês | Acerto | P&L |
|---|---:|---:|---:|---:|
| 0.00 | 88 | 21.0 | 45.5% | -24.7% |
| 0.05 | 73 | 17.4 | 46.6% | -20.0% |
| 0.10 | 61 | 14.6 | 47.5% | -16.7% |
| 0.15 | 49 | 11.7 | 46.9% | -16.5% |

| Referência: sempre short na mesma janela | 88 | 21 | 61.4% | +12.1% |

O modelo combinado **perde para o sempre-short**: com ~39 features e 60–150 dias de treino, ele decora o passado e erra a direção fora da amostra. Mais features piorou.

## 7. Regras simples, testadas para frente

| Regra | Operações | ops/mês | Acerto | P&L | Retorno/op |
|---|---:|---:|---:|---:|---:|
| Sempre short | 88 | 21.0 | 61.4% | +12.1% | +0.14% |
| Short se skew 140–180 > tercil 67% (60d) | 40 | 9.5 | 67.5% | +17.9% | +0.45% |
| Short se skew 148–188 > mediana (60d) | 48 | 11.5 | 62.5% | +12.6% | +0.26% |
| Short se VEX > mediana (60d) | 47 | 11.2 | 68.1% | +3.8% | +0.08% |
| Short se skew 140 tertil OU VEX mediana | 59 | 14.1 | 64.4% | +15.7% | +0.27% |
| Short se skew 140 tertil E VEX mediana | 27 | 6.4 | 74.1% | +5.4% | +0.20% |

Todas são regras short-only: o ganho vem de escolher **quais dias** shortar. As melhores mantêm 62–74% de acerto com 6–14 operações/mês, contra 61% e 21 operações do sempre-short. A de maior frequência com ganho (skew OU VEX) faz 59 operações em 88 dias (14.1/mês), com 64.4% de acerto e P&L +15.7%.

## 8. Resposta direta

| Pergunta | Resposta |
|---|---|
| Qual a maior acurácia honesta? | ~65–68% com filtros de regime (skew 140–180 no tercil alto ou VEX acima da mediana), contra 58% de taxa-base |
| Dá para operar todo dia com vantagem? | Não: o modelo de 39 features faz 45% e P&L −25% |
| Quantas operações por mês? | 21 (todo dia) a 61%; 9–14 com filtro e 62–68% de acerto |
| O que prevê direção? | Nível de IV/regime calmo e skew no tercil alto — fraco e dependente do viés de baixa do período |
| O que prevê magnitude? | GEX negativo: ~43% mais movimento no dia seguinte, estável |
| O que não funciona? | Skew ATM puro, skew spot ±5%, max pain e gregas como direção |

## 9. A melhor regra, mês a mês

Regra de maior frequência com ganho: **short quando `skew 140–180` está acima do tercil 67% OU `VEX` acima da mediana, ambos medidos nos últimos 60 dias** (walk-forward):

| Mês | Operações | Acerto | P&L |
|---|---:|---:|---:|
| 2026-06 | 10 | 60.0% | -0.2% |
| 2026-07 | 14 | 50.0% | -3.9% |
| 2026-08 | 10 | 70.0% | -1.4% |
| 2026-09 | 12 | 58.3% | -2.9% |
| 2026-10 | 4 | 100.0% | +17.5% |
| 2026-11 | 7 | 71.4% | +4.7% |
| 2026-12 | 2 | 100.0% | +2.1% |

O resultado **não é uniforme**: um mês de crash (out/2026) responde pela maior parte do P&L. A acurácia é razoável em quase todos os meses, mas o retorno depende de acertar o dia grande — e isso não é previsível com o que temos.

## 10. O que eu faria a seguir

1. **Separar as duas perguntas**: direção é quase moeda; magnitude tem sinal (GEX). Modelar magnitude serve para sizing e para estruturas de volatilidade, onde a taxa-base de 58% não atrapalha.
2. **Congelar a regra de regime** (skew 140–180 no tercil alto) e rodar 20 operações para frente antes de qualquer conclusão.
3. **Ampliar o banco**: 148 dias e ~40 features é pouco. Faltam fluxo por corretora, basis futuro/à vista, skew 25 delta e dados intradiários.
4. **Parar de otimizar no mesmo conjunto**: qualquer nova feature deve ser avaliada em janela separada, com o número de testes registrado.

## 11. Limitações

- 148 sessões utilizáveis; 40 pregões sem CSV e 4 sem IV em nenhum vencimento.
- O período tem viés de baixa forte (−17,7%), o que favorece qualquer regra short.
- Acurácia ignora magnitude: 58% de acertos com movimentos de 0,2% não paga 42% de erros com movimentos de 1%.
- OI e volume de opções vêm dos arquivos B3; vencimentos sem o par ` Volume).csv` entram com OI zero e diluem `pcr_oi`/`oi_total`.
