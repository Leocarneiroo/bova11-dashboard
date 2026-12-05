# Backtest — Skew de IV × movimento do BOVA11 no pregão seguinte

Gerado em 05/12/2026 12:13 · fonte de skew: `history/bova11_skew_history.json` · fonte de preço: fechamento oficial de `BOVA11.SA` (yfinance).

Reproduzir: `.venv/bin/python scripts/bova11_skew_backtest.py` (ou `--prices <csv>` para reusar um download do yfinance).

## Regra avaliada

| Skew do dia | Previsão | Acerto quando | Erro quando |
|---|---|---|---|
| **positivo** (put IV > call IV) | queda | o pregão seguinte caiu | o pregão seguinte subiu |
| **negativo** (call IV > put IV) | alta | o pregão seguinte subiu | o pregão seguinte caiu |
| **zero / ausente** | nenhuma | não entra na conta | não entra na conta |

Variação medida do fechamento do dia D para o fechamento do pregão seguinte. O skew usado é o valor diário que aparece no dashboard (média simples entre os vencimentos).

## População

| Item | Valor |
|---|---|
| Sessões no histórico | 151 |
| Sem IV em nenhum vencimento | 4 |
| Sem pregão seguinte ainda | 1 |
| **Pregões avaliados** | **146** |

## Resumo

| Recorte | Dias | Acertos | Erros | Acurácia |
|---|---:|---:|---:|---:|
| Skew **positivo** → previu **queda** | 96 | 54 | 42 | **56.2%** |
| Skew **negativo** → previu **alta** | 50 | 19 | 31 | **38.0%** |
| **Geral** | 146 | 73 | 73 | **50.0%** |

Taxa-base do período (o que um palpite cego acertaria): **58.2%** dos pregões caíram e **41.8%** subiram.

| Comparação | Acurácia do sinal | Taxa-base | Ganho |
|---|---:|---:|---:|
| Previu queda | 56.2% | 58.2% (quedas) | -2.0 pp |
| Previu alta | 38.0% | 41.8% (altas) | -3.8 pp |

Significância (teste binomial bilateral, H0 = 50%): geral p=1.00 · queda p=0.26 · alta p=0.12. Nenhum recorte se distingue de cara-ou-coroa com esta amostra.

## Matriz de confusão

|  | Caiu | Subiu |
|---|---:|---:|
| Previu **queda** (skew > 0) | 54 ✅ | 42 ❌ |
| Previu **alta** (skew < 0) | 31 ❌ | 19 ✅ |

## Acurácia por mês

| Mês | Dias | Acertos | Acurácia |
|---|---:|---:|---:|
| mar | 21 | 11 | 52.4% |
| abr | 20 | 7 | 35.0% |
| mai | 12 | 7 | 58.3% |
| jun | 19 | 12 | 63.2% |
| jul | 14 | 9 | 64.3% |
| ago | 12 | 4 | 33.3% |
| set | 14 | 6 | 42.9% |
| out | 14 | 8 | 57.1% |
| nov | 17 | 9 | 52.9% |
| dez | 3 | 0 | 0.0% |

## Acurácia por magnitude do skew

| \|skew\| (pp) | Dias | Acertos | Acurácia |
|---|---:|---:|---:|
| 0–2 | 54 | 24 | 44.4% |
| 2–5 | 39 | 19 | 48.7% |
| 5–10 | 37 | 20 | 54.1% |
| ≥10 | 16 | 10 | 62.5% |

## Leitura

- O skew passou a maior parte do tempo no positivo (96 de 146 dias): a regra "skew > 0 prevê queda" dispara quase 2× mais que a regra oposta, então o resultado geral é dominado pelo lado baixista.
- Nenhum dos dois lados bate a taxa-base: prever queda acerta 56.2% contra 58.2% de quedas que de fato ocorreram; prever alta acerta 38.0% contra 41.8% de altas.
- A acurácia cresce com a magnitude do skew (44.4% → 48.7% → 54.1% → 62.5%): o sinal só carrega alguma informação quando é grande, e mesmo lá a amostra é de 16 dias.
- Dezembro é o pior recorte: 0 de 3, com os dias indo contra o sinal.

## Robustez: sinal majoritário entre vencimentos

Em vez da média do dia, cada vencimento vota (maioria decide o sinal): **76/144 = 52.8%** de acerto.

## Tabela completa (151 sessões, 146 com previsão)

| Dia | Skew (pp) | Sinal | Fechamento | Variação seguinte | Resultado |
|---|---:|---|---|---:|---|
| 03/03 | -2.31 | ALTA | 179.30 → 181.60 | +1.28% | ACERTO |
| 04/03 | +0.35 | BAIXA | 181.60 → 176.75 | -2.67% | ACERTO |
| 05/03 | -0.20 | ALTA | 176.75 → 175.89 | -0.49% | ERRO |
| 06/03 | -0.44 | ALTA | 175.89 → 177.26 | +0.78% | ACERTO |
| 09/03 | +0.75 | BAIXA | 177.26 → 179.75 | +1.40% | ERRO |
| 10/03 | +3.29 | BAIXA | 179.75 → 180.21 | +0.26% | ERRO |
| 11/03 | +3.49 | BAIXA | 180.21 → 175.85 | -2.42% | ACERTO |
| 12/03 | -3.43 | ALTA | 175.85 → 174.55 | -0.74% | ERRO |
| 13/03 | -3.05 | ALTA | 174.55 → 176.55 | +1.15% | ACERTO |
| 16/03 | +0.56 | BAIXA | 176.55 → 176.83 | +0.16% | ERRO |
| 17/03 | +0.68 | BAIXA | 176.83 → 175.80 | -0.58% | ACERTO |
| 18/03 | +0.42 | BAIXA | 175.80 → 177.50 | +0.97% | ERRO |
| 19/03 | +1.83 | BAIXA | 177.50 → 172.30 | -2.93% | ACERTO |
| 20/03 | -1.29 | ALTA | 172.30 → 178.90 | +3.83% | ACERTO |
| 23/03 | +1.41 | BAIXA | 178.90 → 179.19 | +0.16% | ERRO |
| 24/03 | +1.35 | BAIXA | 179.19 → 182.20 | +1.68% | ERRO |
| 25/03 | +1.09 | BAIXA | 182.20 → 179.45 | -1.51% | ACERTO |
| 26/03 | +2.82 | BAIXA | 179.45 → 177.74 | -0.95% | ACERTO |
| 27/03 | +0.33 | BAIXA | 177.74 → 179.00 | +0.71% | ERRO |
| 30/03 | +0.88 | BAIXA | 179.00 → 184.28 | +2.95% | ERRO |
| 31/03 | +9.96 | BAIXA | 184.28 → 184.18 | -0.05% | ACERTO |
| 01/04 | +1.54 | BAIXA | 184.18 → 184.37 | +0.10% | ERRO |
| 02/04 | +3.02 | BAIXA | 184.37 → 184.56 | +0.10% | ERRO |
| 06/04 | +3.03 | BAIXA | 184.56 → 185.00 | +0.24% | ERRO |
| 07/04 | +0.98 | BAIXA | 185.00 → 189.00 | +2.16% | ERRO |
| 08/04 | +5.82 | BAIXA | 189.00 → 191.70 | +1.43% | ERRO |
| 09/04 | +8.55 | BAIXA | 191.70 → 193.84 | +1.12% | ERRO |
| 10/04 | +5.74 | BAIXA | 193.84 → 194.30 | +0.24% | ERRO |
| 13/04 | +5.39 | BAIXA | 194.30 → 195.16 | +0.44% | ERRO |
| 14/04 | +6.00 | BAIXA | 195.16 → 193.86 | -0.67% | ACERTO |
| 15/04 | -0.66 | ALTA | 193.86 → 193.05 | -0.42% | ERRO |
| 16/04 | +3.00 | BAIXA | 193.05 → 192.10 | -0.49% | ACERTO |
| 17/04 | -1.34 | ALTA | 192.10 → 192.64 | +0.28% | ACERTO |
| 20/04 | +1.20 | BAIXA | 192.64 → 189.33 | -1.72% | ACERTO |
| 22/04 | -0.69 | ALTA | 189.33 → 187.87 | -0.77% | ERRO |
| 23/04 | -3.23 | ALTA | 187.87 → 187.01 | -0.46% | ERRO |
| 24/04 | -2.43 | ALTA | 187.01 → 186.06 | -0.51% | ERRO |
| 27/04 | -5.17 | ALTA | 186.06 → 185.16 | -0.48% | ERRO |
| 28/04 | +0.28 | BAIXA | 185.16 → 181.03 | -2.23% | ACERTO |
| 29/04 | -0.64 | ALTA | 181.03 → 184.09 | +1.69% | ACERTO |
| 30/04 | +1.70 | BAIXA | 184.09 → 181.76 | -1.27% | ACERTO |
| 04/05 | +0.13 | BAIXA | 181.76 → 183.27 | +0.83% | ERRO |
| 05/05 | +1.17 | BAIXA | 183.27 → 184.25 | +0.53% | ERRO |
| 06/05 | +2.17 | BAIXA | 184.25 → 179.70 | -2.47% | ACERTO |
| 14/05 | +3.12 | BAIXA | 175.16 → 173.88 | -0.73% | ACERTO |
| 18/05 | +5.97 | BAIXA | 174.00 → 170.87 | -1.80% | ACERTO |
| 20/05 | +5.97 | BAIXA | 173.95 → 174.17 | +0.13% | ERRO |
| 21/05 | +0.70 | BAIXA | 174.17 → 173.30 | -0.50% | ACERTO |
| 25/05 | +7.91 | BAIXA | 174.48 → 173.29 | -0.68% | ACERTO |
| 26/05 | +7.99 | BAIXA | 173.29 → 172.54 | -0.43% | ACERTO |
| 27/05 | -2.41 | ALTA | 172.54 → 171.70 | -0.49% | ERRO |
| 28/05 | -7.11 | ALTA | 171.70 → 170.75 | -0.55% | ERRO |
| 29/05 | +0.17 | BAIXA | 170.75 → 169.12 | -0.95% | ACERTO |
| 01/06 | +0.97 | BAIXA | 169.12 → 171.43 | +1.37% | ERRO |
| 02/06 | +5.96 | BAIXA | 171.43 → 167.28 | -2.42% | ACERTO |
| 03/06 | +4.77 | BAIXA | 167.28 → 165.75 | -0.91% | ACERTO |
| 05/06 | -2.85 | ALTA | 165.75 → 165.50 | -0.15% | ERRO |
| 08/06 | +0.45 | BAIXA | 165.50 → 166.42 | +0.56% | ERRO |
| 09/06 | +0.23 | BAIXA | 166.42 → 165.82 | -0.36% | ACERTO |
| 10/06 | +3.26 | BAIXA | 165.82 → 168.70 | +1.74% | ERRO |
| 11/06 | +13.15 | BAIXA | 168.70 → 167.92 | -0.46% | ACERTO |
| 12/06 | +2.98 | BAIXA | 167.92 → 167.59 | -0.20% | ACERTO |
| 15/06 | +3.11 | BAIXA | 167.59 → 166.35 | -0.74% | ACERTO |
| 16/06 | -2.77 | ALTA | 166.35 → 165.14 | -0.73% | ERRO |
| 17/06 | -17.00 | ALTA | 165.14 → 165.38 | +0.15% | ACERTO |
| 19/06 | -1.55 | ALTA | 165.13 → 167.12 | +1.21% | ACERTO |
| 22/06 | +0.05 | BAIXA | 167.12 → 168.21 | +0.65% | ERRO |
| 23/06 | +3.50 | BAIXA | 168.21 → 167.61 | -0.36% | ACERTO |
| 24/06 | +5.04 | BAIXA | 167.61 → 169.00 | +0.83% | ERRO |
| 26/06 | +2.88 | BAIXA | 170.22 → 170.21 | -0.01% | ACERTO |
| 29/06 | +5.85 | BAIXA | 170.21 → 169.05 | -0.68% | ACERTO |
| 30/06 | +0.08 | BAIXA | 169.05 → 168.80 | -0.15% | ACERTO |
| 01/07 | +2.55 | BAIXA | 168.80 → 169.90 | +0.65% | ERRO |
| 02/07 | +12.68 | BAIXA | 169.90 → 171.11 | +0.71% | ERRO |
| 06/07 | +3.21 | BAIXA | 169.25 → 169.03 | -0.13% | ACERTO |
| 07/07 | +3.52 | BAIXA | 169.03 → 167.56 | -0.87% | ACERTO |
| 08/07 | -10.88 | ALTA | 167.56 → 169.80 | +1.34% | ACERTO |
| 13/07 | -2.06 | ALTA | 172.25 → 173.60 | +0.78% | ACERTO |
| 14/07 | +10.91 | BAIXA | 173.60 → 172.76 | -0.48% | ACERTO |
| 15/07 | -0.41 | ALTA | 172.76 → 170.77 | -1.15% | ERRO |
| 16/07 | +6.24 | BAIXA | 170.77 → 170.63 | -0.08% | ACERTO |
| 17/07 | +1.18 | BAIXA | 170.63 → 170.30 | -0.19% | ACERTO |
| 21/07 | +2.24 | BAIXA | 170.34 → 174.70 | +2.56% | ERRO |
| 23/07 | — | — | — | — | sem IV no dia |
| 28/07 | +9.43 | BAIXA | 173.74 → 170.55 | -1.84% | ACERTO |
| 29/07 | -8.80 | ALTA | 170.55 → 174.31 | +2.20% | ACERTO |
| 30/07 | +14.97 | BAIXA | 174.31 → 175.02 | +0.41% | ERRO |
| 03/08 | +9.03 | BAIXA | 174.90 → 174.85 | -0.03% | ACERTO |
| 04/08 | +0.99 | BAIXA | 174.85 → 174.70 | -0.09% | ACERTO |
| 05/08 | -1.45 | ALTA | 174.70 → 172.04 | -1.52% | ERRO |
| 06/08 | -11.31 | ALTA | 172.04 → 169.37 | -1.55% | ERRO |
| 11/08 | -1.75 | ALTA | 165.05 → 164.67 | -0.23% | ERRO |
| 12/08 | -1.70 | ALTA | 164.67 → 164.15 | -0.32% | ERRO |
| 13/08 | -2.78 | ALTA | 164.15 → 163.90 | -0.15% | ERRO |
| 18/08 | -2.06 | ALTA | 163.55 → 165.00 | +0.89% | ACERTO |
| 20/08 | +1.08 | BAIXA | 165.00 → 168.33 | +2.02% | ERRO |
| 24/08 | +5.55 | BAIXA | 169.01 → 171.88 | +1.70% | ERRO |
| 25/08 | +8.07 | BAIXA | 171.88 → 171.82 | -0.03% | ACERTO |
| 31/08 | +6.19 | BAIXA | 174.78 → 177.10 | +1.33% | ERRO |
| 01/09 | +7.42 | BAIXA | 177.10 → 182.27 | +2.92% | ERRO |
| 02/09 | +9.80 | BAIXA | 182.27 → 182.25 | -0.01% | ACERTO |
| 03/09 | +4.04 | BAIXA | 182.25 → 181.94 | -0.17% | ACERTO |
| 04/09 | +1.70 | BAIXA | 181.94 → 184.79 | +1.57% | ERRO |
| 08/09 | +8.68 | BAIXA | 184.79 → 182.87 | -1.04% | ACERTO |
| 09/09 | +11.92 | BAIXA | 182.87 → 185.21 | +1.28% | ERRO |
| 10/09 | +8.35 | BAIXA | 185.21 → 183.85 | -0.73% | ACERTO |
| 17/09 | -2.25 | ALTA | 183.28 → 182.47 | -0.44% | ERRO |
| 21/09 | +6.99 | BAIXA | 183.95 → 184.30 | +0.19% | ERRO |
| 22/09 | +3.71 | BAIXA | 184.30 → 182.86 | -0.78% | ACERTO |
| 23/09 | -2.73 | ALTA | 182.86 → 180.87 | -1.09% | ERRO |
| 24/09 | -6.65 | ALTA | 180.87 → 180.82 | -0.03% | ERRO |
| 28/09 | -1.06 | ALTA | 180.18 → 181.05 | +0.48% | ACERTO |
| 30/09 | +9.08 | BAIXA | 184.08 → 184.41 | +0.18% | ERRO |
| 01/10 | -0.32 | ALTA | 184.41 → 190.00 | +3.03% | ACERTO |
| 05/10 | — | — | — | — | sem IV no dia |
| 06/10 | -15.71 | ALTA | 202.50 → 201.25 | -0.62% | ERRO |
| 07/10 | -34.10 | ALTA | 201.25 → 203.08 | +0.91% | ACERTO |
| 08/10 | — | — | — | — | sem IV no dia |
| 09/10 | — | — | — | — | sem IV no dia |
| 13/10 | +0.38 | BAIXA | 203.60 → 203.65 | +0.02% | ERRO |
| 14/10 | +6.36 | BAIXA | 203.65 → 201.39 | -1.11% | ACERTO |
| 20/10 | +15.13 | BAIXA | 205.01 → 203.50 | -0.74% | ACERTO |
| 21/10 | -1.14 | ALTA | 203.50 → 200.96 | -1.25% | ERRO |
| 22/10 | -16.11 | ALTA | 200.96 → 201.69 | +0.36% | ACERTO |
| 23/10 | +6.24 | BAIXA | 201.69 → 172.42 | -14.51% | ACERTO |
| 26/10 | -2.31 | ALTA | 172.42 → 173.00 | +0.34% | ACERTO |
| 27/10 | -0.24 | ALTA | 173.00 → 168.47 | -2.62% | ERRO |
| 28/10 | -0.35 | ALTA | 168.47 → 166.51 | -1.16% | ERRO |
| 29/10 | -4.94 | ALTA | 166.51 → 165.40 | -0.67% | ERRO |
| 30/10 | +1.51 | BAIXA | 165.40 → 163.01 | -1.44% | ACERTO |
| 03/11 | +4.27 | BAIXA | 163.01 → 164.82 | +1.11% | ERRO |
| 04/11 | +14.28 | BAIXA | 164.82 → 163.03 | -1.09% | ACERTO |
| 05/11 | -5.13 | ALTA | 163.03 → 165.93 | +1.78% | ACERTO |
| 09/11 | +14.55 | BAIXA | 169.67 → 168.85 | -0.48% | ACERTO |
| 10/11 | +6.63 | BAIXA | 168.85 → 169.20 | +0.21% | ERRO |
| 11/11 | -1.63 | ALTA | 169.20 → 168.55 | -0.38% | ERRO |
| 12/11 | +4.22 | BAIXA | 168.55 → 169.68 | +0.67% | ERRO |
| 13/11 | +1.90 | BAIXA | 169.68 → 166.58 | -1.83% | ACERTO |
| 16/11 | +1.89 | BAIXA | 166.58 → 167.42 | +0.50% | ERRO |
| 17/11 | +6.87 | BAIXA | 167.42 → 164.40 | -1.80% | ACERTO |
| 18/11 | -8.80 | ALTA | 164.40 → 163.60 | -0.49% | ERRO |
| 19/11 | -1.54 | ALTA | 163.60 → 162.35 | -0.76% | ERRO |
| 23/11 | +0.71 | BAIXA | 162.35 → 161.49 | -0.53% | ACERTO |
| 25/11 | +4.55 | BAIXA | 164.01 → 174.49 | +6.39% | ERRO |
| 26/11 | +29.03 | BAIXA | 174.49 → 174.01 | -0.28% | ACERTO |
| 27/11 | -0.06 | ALTA | 174.01 → 175.97 | +1.13% | ACERTO |
| 30/11 | +7.42 | BAIXA | 175.97 → 171.87 | -2.33% | ACERTO |
| 01/12 | -10.36 | ALTA | 171.87 → 170.17 | -0.99% | ERRO |
| 02/12 | -4.80 | ALTA | 170.17 → 168.36 | -1.06% | ERRO |
| 03/12 | -6.47 | ALTA | 168.36 → 167.55 | -0.48% | ERRO |
| 04/12 | -3.09 | — | — | — | aguardando pregão seguinte |

## Só os erros (73)

| Dia | Skew (pp) | Sinal | Fechamento | Variação seguinte | Resultado |
|---|---:|---|---|---:|---|
| 05/03 | -0.20 | ALTA | 176.75 → 175.89 | -0.49% | ERRO |
| 09/03 | +0.75 | BAIXA | 177.26 → 179.75 | +1.40% | ERRO |
| 10/03 | +3.29 | BAIXA | 179.75 → 180.21 | +0.26% | ERRO |
| 12/03 | -3.43 | ALTA | 175.85 → 174.55 | -0.74% | ERRO |
| 16/03 | +0.56 | BAIXA | 176.55 → 176.83 | +0.16% | ERRO |
| 18/03 | +0.42 | BAIXA | 175.80 → 177.50 | +0.97% | ERRO |
| 23/03 | +1.41 | BAIXA | 178.90 → 179.19 | +0.16% | ERRO |
| 24/03 | +1.35 | BAIXA | 179.19 → 182.20 | +1.68% | ERRO |
| 27/03 | +0.33 | BAIXA | 177.74 → 179.00 | +0.71% | ERRO |
| 30/03 | +0.88 | BAIXA | 179.00 → 184.28 | +2.95% | ERRO |
| 01/04 | +1.54 | BAIXA | 184.18 → 184.37 | +0.10% | ERRO |
| 02/04 | +3.02 | BAIXA | 184.37 → 184.56 | +0.10% | ERRO |
| 06/04 | +3.03 | BAIXA | 184.56 → 185.00 | +0.24% | ERRO |
| 07/04 | +0.98 | BAIXA | 185.00 → 189.00 | +2.16% | ERRO |
| 08/04 | +5.82 | BAIXA | 189.00 → 191.70 | +1.43% | ERRO |
| 09/04 | +8.55 | BAIXA | 191.70 → 193.84 | +1.12% | ERRO |
| 10/04 | +5.74 | BAIXA | 193.84 → 194.30 | +0.24% | ERRO |
| 13/04 | +5.39 | BAIXA | 194.30 → 195.16 | +0.44% | ERRO |
| 15/04 | -0.66 | ALTA | 193.86 → 193.05 | -0.42% | ERRO |
| 22/04 | -0.69 | ALTA | 189.33 → 187.87 | -0.77% | ERRO |
| 23/04 | -3.23 | ALTA | 187.87 → 187.01 | -0.46% | ERRO |
| 24/04 | -2.43 | ALTA | 187.01 → 186.06 | -0.51% | ERRO |
| 27/04 | -5.17 | ALTA | 186.06 → 185.16 | -0.48% | ERRO |
| 04/05 | +0.13 | BAIXA | 181.76 → 183.27 | +0.83% | ERRO |
| 05/05 | +1.17 | BAIXA | 183.27 → 184.25 | +0.53% | ERRO |
| 20/05 | +5.97 | BAIXA | 173.95 → 174.17 | +0.13% | ERRO |
| 27/05 | -2.41 | ALTA | 172.54 → 171.70 | -0.49% | ERRO |
| 28/05 | -7.11 | ALTA | 171.70 → 170.75 | -0.55% | ERRO |
| 01/06 | +0.97 | BAIXA | 169.12 → 171.43 | +1.37% | ERRO |
| 05/06 | -2.85 | ALTA | 165.75 → 165.50 | -0.15% | ERRO |
| 08/06 | +0.45 | BAIXA | 165.50 → 166.42 | +0.56% | ERRO |
| 10/06 | +3.26 | BAIXA | 165.82 → 168.70 | +1.74% | ERRO |
| 16/06 | -2.77 | ALTA | 166.35 → 165.14 | -0.73% | ERRO |
| 22/06 | +0.05 | BAIXA | 167.12 → 168.21 | +0.65% | ERRO |
| 24/06 | +5.04 | BAIXA | 167.61 → 169.00 | +0.83% | ERRO |
| 01/07 | +2.55 | BAIXA | 168.80 → 169.90 | +0.65% | ERRO |
| 02/07 | +12.68 | BAIXA | 169.90 → 171.11 | +0.71% | ERRO |
| 15/07 | -0.41 | ALTA | 172.76 → 170.77 | -1.15% | ERRO |
| 21/07 | +2.24 | BAIXA | 170.34 → 174.70 | +2.56% | ERRO |
| 30/07 | +14.97 | BAIXA | 174.31 → 175.02 | +0.41% | ERRO |
| 05/08 | -1.45 | ALTA | 174.70 → 172.04 | -1.52% | ERRO |
| 06/08 | -11.31 | ALTA | 172.04 → 169.37 | -1.55% | ERRO |
| 11/08 | -1.75 | ALTA | 165.05 → 164.67 | -0.23% | ERRO |
| 12/08 | -1.70 | ALTA | 164.67 → 164.15 | -0.32% | ERRO |
| 13/08 | -2.78 | ALTA | 164.15 → 163.90 | -0.15% | ERRO |
| 20/08 | +1.08 | BAIXA | 165.00 → 168.33 | +2.02% | ERRO |
| 24/08 | +5.55 | BAIXA | 169.01 → 171.88 | +1.70% | ERRO |
| 31/08 | +6.19 | BAIXA | 174.78 → 177.10 | +1.33% | ERRO |
| 01/09 | +7.42 | BAIXA | 177.10 → 182.27 | +2.92% | ERRO |
| 04/09 | +1.70 | BAIXA | 181.94 → 184.79 | +1.57% | ERRO |
| 09/09 | +11.92 | BAIXA | 182.87 → 185.21 | +1.28% | ERRO |
| 17/09 | -2.25 | ALTA | 183.28 → 182.47 | -0.44% | ERRO |
| 21/09 | +6.99 | BAIXA | 183.95 → 184.30 | +0.19% | ERRO |
| 23/09 | -2.73 | ALTA | 182.86 → 180.87 | -1.09% | ERRO |
| 24/09 | -6.65 | ALTA | 180.87 → 180.82 | -0.03% | ERRO |
| 30/09 | +9.08 | BAIXA | 184.08 → 184.41 | +0.18% | ERRO |
| 06/10 | -15.71 | ALTA | 202.50 → 201.25 | -0.62% | ERRO |
| 13/10 | +0.38 | BAIXA | 203.60 → 203.65 | +0.02% | ERRO |
| 21/10 | -1.14 | ALTA | 203.50 → 200.96 | -1.25% | ERRO |
| 27/10 | -0.24 | ALTA | 173.00 → 168.47 | -2.62% | ERRO |
| 28/10 | -0.35 | ALTA | 168.47 → 166.51 | -1.16% | ERRO |
| 29/10 | -4.94 | ALTA | 166.51 → 165.40 | -0.67% | ERRO |
| 03/11 | +4.27 | BAIXA | 163.01 → 164.82 | +1.11% | ERRO |
| 10/11 | +6.63 | BAIXA | 168.85 → 169.20 | +0.21% | ERRO |
| 11/11 | -1.63 | ALTA | 169.20 → 168.55 | -0.38% | ERRO |
| 12/11 | +4.22 | BAIXA | 168.55 → 169.68 | +0.67% | ERRO |
| 16/11 | +1.89 | BAIXA | 166.58 → 167.42 | +0.50% | ERRO |
| 18/11 | -8.80 | ALTA | 164.40 → 163.60 | -0.49% | ERRO |
| 19/11 | -1.54 | ALTA | 163.60 → 162.35 | -0.76% | ERRO |
| 25/11 | +4.55 | BAIXA | 164.01 → 174.49 | +6.39% | ERRO |
| 01/12 | -10.36 | ALTA | 171.87 → 170.17 | -0.99% | ERRO |
| 02/12 | -4.80 | ALTA | 170.17 → 168.36 | -1.06% | ERRO |
| 03/12 | -6.47 | ALTA | 168.36 → 167.55 | -0.48% | ERRO |

## Ressalvas

- O skew é a média simples entre os vencimentos do dia; dias com `count` baixo (poucos strikes no range) carregam ruído maior.
- O histórico foi recalculado em lote com o range atual (148–188); entradas antigas que não têm mais CSV em `data/` mantêm o valor da época, com largura de range diferente.
- `23/jul`, `05/out`, `08/out` e `09/out` não têm IV em nenhum vencimento e ficam fora do teste.
- O último pregão (04/dez) depende do fechamento de 07/dez, que ainda não existe.
