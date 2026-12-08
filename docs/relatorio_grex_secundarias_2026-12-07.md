# Relatório de gregas secundárias

Sessões: **04/12/2026** (spot 167.55) e **07/12/2026** (spot 166.36). Gerado em 07/12/2026 22:50.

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
| 04/12 | 400 | 16% | 90% (210M de 234M) |
| 07/12 | 408 | 17% | 87% (180M de 206M) |

As gregas secundárias só existem para contratos com IV. A perda por pernas é grande, mas por OI é pequena: as opções sem IV são as ilíquidas.

## 3. Resumo por sessão (agregado ponderado por OI)

| Grega | 04/12 | 07/12 | Variação |
|---|---:|---:|---:|
| CEX (charm/dia × OI) | -0.834M | -1.707M | +105% |
| Vanna (× OI) | 0.08B | 0.08B | +1% |
| Vomma (× OI) | +4.57e+09 | +4.05e+09 | -11% |
| Color (ΔΓ/dia × OI) | -2.40e+05 | -1.72e+05 | -28% |
| Speed (dΓ/dS × OI) | +3.61e+05 | +7.87e+05 | +118% |

Sinais: vanna agregada é **positiva** (a exposição a vol cresce quando o spot sobe); vomma positivo (choque de vol aumenta o vega); color **negativo** (o gamma cresce conforme o vencimento se aproxima); speed positivo no miolo.

## 4. Charm por vencimento (CEX, 07/12)

| Vencimento | T (dias) | CEX |
|---|---:|---:|
| 11 dez W2 | 4 | -1.539M |
| 18 dez Mensal | 11 | -0.127M |
| 23 dez W4 | 16 | -0.006M |
| 30 dez W5 | 23 | -0.001M |
| 15 jan Mensal | 39 | -0.034M |

O charm se concentra no vencimento mais curto porque cresce como 1/√T: o 11 dez responde por ~90% do total. Na sexta (T = 0) ele diverge e deixa de ser confiável.

## 5. Top strikes por grega (07/12)

| Grega | Strikes dominantes |
|---|---|
| Charm (CEX) | K169 -0.611M, K171 -0.538M, K170 -0.536M, K175 -0.076M, K160 +0.053M, K180 -0.035M |
| Vomma | K171 +4.35e+08, K175 +3.99e+08, K170 +3.79e+08, K169 +2.49e+08, K180 +2.27e+08, K177 +1.44e+08 |
| Color | K169 -1.27e+05, K170 -3.84e+04, K165 -1.52e+04, K168 -1.31e+04, K166 -1.13e+04, K164 -7.82e+03 |
| Speed | K169 +2.69e+05, K170 +2.61e+05, K171 +2.43e+05, K175 +3.55e+04, K160 -2.51e+04, K172 +1.71e+04 |

## 6. Região ATM 162–172 (07/12)

| Strike | CEX | Vomma | Color | Speed |
|---:|---:|---:|---:|---:|
| 162 | +0.023M | +4.13e+07 | -2.17e+03 | -1.28e+04 |
| 163 | +0.018M | +2.53e+07 | -3.18e+03 | -1.03e+04 |
| 164 | +0.025M | +1.69e+07 | -7.82e+03 | -1.35e+04 |
| 165 | +0.022M | +1.22e+07 | -1.52e+04 | -1.52e+04 |
| 166 | +0.003M | +4.00e+05 | -1.13e+04 | -4.11e+03 |
| 167 | -0.006M | +1.14e+06 | -7.40e+03 | +1.25e+03 |
| 168 | -0.028M | +1.49e+07 | -1.31e+04 | +1.12e+04 |
| 169 | -0.611M | +2.49e+08 | -1.27e+05 | +2.69e+05 |
| 170 | -0.536M | +3.79e+08 | -3.84e+04 | +2.61e+05 |
| 171 | -0.538M | +4.35e+08 | +4.31e+03 | +2.43e+05 |
| 172 | -0.034M | +9.60e+07 | -3.95e+02 | +1.71e+04 |

## 7. Leitura

- Charm, color e vomma se concentram no mesmo miolo **169–171** — o mesmo cluster dos max pains (170 do 11 dez; 173 do 18 dez e 15 jan).
- O CEX ficou ~2× mais negativo em um dia (de -0.834M para -1.707M), quase todo no 11 dez: o decaimento de delta do livro é o efeito de curto prazo mais forte desta semana.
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
