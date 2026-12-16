# Relatório de gregas secundárias

Sessões: **09/12/2026** (spot 165.88) e **15/12/2026** (spot 160.30). Gerado em 15/12/2026 21:19.

Reproduzir: `.venv/bin/python scripts/bova11_greek_secondary.py`

## 1. O que existe nos dados

| Grega | Origem | Precisa de |
|---|---|---|
| Delta, gamma, theta, vega, rho | direto do CSV da B3 | — |
| Open interest, volume | arquivo ` Volume).csv` | — |
| Volatilidade implícita | CSV de fechamento | — |
| **Charm** (dΔ/dT) | derivada | IV, T, spot |
| **Vanna** (d²V/dSdσ) | derivada | IV, T, spot |
| **Vomma** (d²V/dσ²) | derivada | IV, T, spot |
| **Color** (dΓ/dT) | derivada por diferença finita de 1 dia | IV, T, spot |
| **Speed** (d³V/dS³) | derivada | IV, T, spot |

Fórmulas em Black-Scholes europeu com `r = q = 0` (a mesma convenção do módulo CEX do dashboard).

## 2. Cobertura

| Sessão | Pernas | Sem IV (com OI) | OI com IV |
|---|---:|---:|---:|
| 09/12 | 408 | 16% | 89% (192M de 216M) |
| 15/12 | 378 | 22% | 71% (146M de 205M) |

As gregas secundárias só existem para contratos com IV. As pernas sem IV (com ou sem OI) são 28% em 09/12 e 33% em 15/12; a cobertura de OI da tabela mostra o peso que isso tem no agregado.

## 3. Resumo por sessão (agregado ponderado por OI)

| Grega | 09/12 | 15/12 | Variação |
|---|---:|---:|---:|
| CEX (charm/dia × OI) | -2.984M | -0.136M | -95% |
| Vanna (× OI) | 0.08B | 0.05B | -36% |
| Vomma (× OI) | +4.09e+09 | +3.00e+09 | -27% |
| Color (ΔΓ/dia × OI) | +1.17e+05 | -1.31e+04 | -111% |
| Speed (dΓ/dS × OI) | +1.14e+06 | +1.56e+05 | -86% |

Como ler o sinal: vanna positiva = a exposição a vol cresce quando o spot sobe; vomma positivo = choque de vol aumenta o vega; color é dΓ/dT por dia (negativo = o gamma cresce conforme o vencimento se aproxima, positivo = diminui); speed é dΓ/dS.

## 4. Charm por vencimento (CEX, 15/12)

| Vencimento | T (dias) | CEX |
|---|---:|---:|
| 18 dez Mensal | 3 | +0.057M |
| 23 dez W4 | 8 | -0.013M |
| 30 dez W5 | 15 | -0.005M |
| 8 jan W1 | 24 | -0.136M |
| 15 jan Mensal | 31 | -0.039M |

O maior |CEX| está em **8 jan W1** (T = 24 dias), com 54% da soma dos módulos por vencimento. A magnitude depende do OI com IV de cada série — não só de T — e no próprio dia do vencimento (T = 0) o charm diverge e deixa de ser confiável.

## 5. Top strikes por grega (15/12)

| Grega | Strikes dominantes |
|---|---|
| Charm (CEX) | K165 -0.087M, K163 -0.076M, K166 -0.068M, K167 -0.061M, K162 -0.060M, K150 +0.058M |
| Vomma | K175 +3.71e+08, K165 +3.33e+08, K167 +3.13e+08, K163 +2.23e+08, K170 +1.59e+08, K180 +1.18e+08 |
| Color | K160 -6.13e+04, K161 -2.77e+04, K163 -1.86e+04, K162 -1.80e+04, K158 -1.33e+04, K159 -1.27e+04 |
| Speed | K165 +5.55e+04, K162 +5.49e+04, K163 +5.26e+04, K167 +3.45e+04, K158 -2.94e+04, K164 +2.55e+04 |

## 6. Região em torno do spot (152–168, 15/12)

| Strike | CEX | Vomma | Color | Speed |
|---:|---:|---:|---:|---:|
| 152 | +0.016M | +4.06e+07 | +2.97e+03 | -6.03e+03 |
| 153 | +0.027M | +3.85e+07 | +6.02e+03 | -1.07e+04 |
| 154 | +0.036M | +3.79e+07 | +6.12e+03 | -1.48e+04 |
| 155 | +0.035M | +4.74e+07 | +5.24e+03 | -1.89e+04 |
| 156 | +0.044M | +3.75e+07 | +3.81e+03 | -2.55e+04 |
| 157 | +0.034M | +2.55e+07 | -2.85e+03 | -1.88e+04 |
| 158 | +0.056M | +1.99e+07 | -1.33e+04 | -2.94e+04 |
| 159 | +0.023M | +5.02e+06 | -1.27e+04 | -1.46e+04 |
| 160 | +0.021M | +1.27e+06 | -6.13e+04 | -2.45e+04 |
| 161 | -0.026M | +3.83e+06 | -2.77e+04 | +1.91e+04 |
| 162 | -0.060M | +2.55e+07 | -1.80e+04 | +5.49e+04 |
| 163 | -0.076M | +2.23e+08 | -1.86e+04 | +5.26e+04 |
| 164 | -0.038M | +4.20e+07 | +1.90e+03 | +2.55e+04 |
| 165 | -0.087M | +3.33e+08 | -1.46e+02 | +5.55e+04 |
| 166 | -0.068M | +4.93e+07 | +5.05e+03 | +2.22e+04 |
| 167 | -0.061M | +3.13e+08 | +4.80e+03 | +3.45e+04 |
| 168 | -0.026M | +5.75e+07 | +1.21e+04 | +1.50e+04 |

## 7. Leitura

- Color (dΓ/dT) se concentra em K160 (-6.13e+04), K161 (-2.77e+04), K163 (-1.86e+04); charm (CEX) em K165 (-0.087M), K163 (-0.076M), K166 (-0.068M) — o miolo em volta do spot 160.30.
- O CEX recuou para 5% do valor anterior entre as sessões (de -2.984M para -0.136M); o maior módulo por vencimento é **8 jan W1** (54% da soma dos módulos). Charm é o decaimento de delta do livro por dia e é amplificado pelo OI com IV, não apenas pelo prazo.
- Color negativo: o gamma **cresce** conforme o vencimento se aproxima, amplificando movimentos até a data de exercício.
- Speed variou (de +1.14e+06 para +1.56e+05): o perfil de gamma ao redor do spot está menos pontudo.
- Vomma positivo no miolo: um choque de IV aumenta a exposição a vol onde está o OI grande.

## 8. Limitações

- Modelo **europeu**; opções da B3 são americanas e carregam prêmio de exercício antecipado.
- `r = q = 0`; juros e dividendos do período ignorados.
- Unidades de vomma/color/speed **não são R$**: servem para comparar concentração e sinal, não para somar com GEX/DEX.
- Color calculado por diferença finita de 1 dia, não por fórmula fechada.
- Charm e color divergem quando T → 0; não usar no próprio dia do vencimento.
- IV ausente em parte dos contratos (seção 2) e IV ruidosa em séries finas (ex.: 30 dez W5).
