# Relatório de gregas secundárias

Sessões: **07/12/2026** (spot 166.36) e **08/12/2026** (spot 165.10). Gerado em 08/12/2026 20:37.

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

| Sessão | Pernas | Sem IV | OI com IV |
|---|---:|---:|---:|
| 07/12 | 408 | 17% | 87% (180M de 206M) |
| 08/12 | 410 | 16% | 71% (147M de 207M) |

As gregas secundárias só existem para contratos com IV. A perda por pernas é grande, mas por OI é pequena: as opções sem IV são as ilíquidas.

## 3. Resumo por sessão (agregado ponderado por OI)

| Grega | 07/12 | 08/12 | Variação |
|---|---:|---:|---:|
| CEX (charm/dia × OI) | -1.707M | -1.067M | -37% |
| Vanna (× OI) | 0.08B | 0.05B | -37% |
| Vomma (× OI) | +4.05e+09 | +3.74e+09 | -8% |
| Color (ΔΓ/dia × OI) | -1.72e+05 | +8.96e+04 | -152% |
| Speed (dΓ/dS × OI) | +7.87e+05 | +5.60e+05 | -29% |

Como ler o sinal: vanna positiva = a exposição a vol cresce quando o spot sobe; vomma positivo = choque de vol aumenta o vega; color é dΓ/dT por dia (negativo = o gamma cresce conforme o vencimento se aproxima, positivo = diminui); speed é dΓ/dS.

## 4. Charm por vencimento (CEX, 08/12)

| Vencimento | T (dias) | CEX |
|---|---:|---:|
| 11 dez W2 | 3 | -0.941M |
| 18 dez Mensal | 10 | -0.078M |
| 23 dez W4 | 15 | -0.008M |
| 30 dez W5 | 22 | -0.002M |
| 15 jan Mensal | 38 | -0.037M |

O charm se concentra no vencimento mais curto porque cresce como 1/√T: o 11 dez responde por ~90% do total. Na sexta (T = 0) ele diverge e deixa de ser confiável.

## 5. Top strikes por grega (08/12)

| Grega | Strikes dominantes |
|---|---|
| Charm (CEX) | K169 -0.482M, K170 -0.311M, K171 -0.243M, K175 -0.081M, K160 +0.056M, K168 -0.055M |
| Vomma | K175 +4.62e+08, K170 +3.00e+08, K169 +2.86e+08, K171 +2.65e+08, K180 +1.88e+08, K177 +1.40e+08 |
| Color | K171 +5.54e+04, K170 +3.96e+04, K165 -1.83e+04, K164 -1.52e+04, K166 -1.47e+04, K169 +9.43e+03 |
| Speed | K169 +2.51e+05, K170 +1.64e+05, K171 +1.28e+05, K175 +3.73e+04, K168 +3.06e+04, K160 -2.93e+04 |

## 6. Região ATM 162–172 (08/12)

| Strike | CEX | Vomma | Color | Speed |
|---:|---:|---:|---:|---:|
| 162 | +0.026M | +2.84e+07 | -4.50e+03 | -1.57e+04 |
| 163 | +0.017M | +1.31e+07 | -5.76e+03 | -1.10e+04 |
| 164 | +0.020M | +5.32e+06 | -1.52e+04 | -1.37e+04 |
| 165 | +0.000M | -1.12e+05 | -1.83e+04 | -4.19e+03 |
| 166 | -0.017M | +4.33e+06 | -1.47e+04 | +7.79e+03 |
| 167 | -0.023M | +1.49e+07 | -8.11e+03 | +1.21e+04 |
| 168 | -0.055M | +5.55e+07 | -9.40e+03 | +3.06e+04 |
| 169 | -0.482M | +2.86e+08 | +9.43e+03 | +2.51e+05 |
| 170 | -0.311M | +3.00e+08 | +3.96e+04 | +1.64e+05 |
| 171 | -0.243M | +2.65e+08 | +5.54e+04 | +1.28e+05 |
| 172 | -0.030M | +7.66e+07 | +3.19e+03 | +1.36e+04 |

## 7. Leitura

- Charm, color e vomma se concentram no mesmo miolo **169–171** — o mesmo cluster dos max pains (170 do 11 dez; 173 do 18 dez e 15 jan).
- O CEX ficou ~2× mais negativo em um dia (de -1.707M para -1.067M), quase todo no 11 dez: o decaimento de delta do livro é o efeito de curto prazo mais forte desta semana.
- Color negativo significa que o gamma cresce até o vencimento: a amplificação de movimentos aumenta até sexta, na direção que o mercado andar.
- Speed mais que dobrou: o perfil de gamma ao redor do spot está mais pontudo, o que amplia movimentos perto de 169–171.
- Vomma positivo no miolo: um choque de IV aumenta a exposição a vol exatamente onde está o OI grande.

## 8. Limitações

- Modelo **europeu**; opções da B3 são americanas e carregam prêmio de exercício antecipado.
- `r = q = 0`; juros e dividendos do período ignorados.
- Unidades de vomma/color/speed **não são R$**: servem para comparar concentração e sinal, não para somar com GEX/DEX.
- Color calculado por diferença finita de 1 dia, não por fórmula fechada.
- Charm e color divergem quando T → 0; não usar no próprio dia do vencimento.
- IV ausente em parte dos contratos (seção 2) e IV ruidosa em séries finas (ex.: 30 dez W5).
