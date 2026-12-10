# Relatório de gregas secundárias

Sessões: **08/12/2026** (spot 165.10) e **09/12/2026** (spot 165.88). Gerado em 09/12/2026 21:03.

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
| 08/12 | 410 | 16% | 71% (147M de 207M) |
| 09/12 | 408 | 16% | 89% (192M de 216M) |

As gregas secundárias só existem para contratos com IV. Além das pernas com OI sem IV na tabela, 29% e 28% de todas as pernas também não têm IV — mas a perda por OI é pequena: as opções sem IV são as ilíquidas.

## 3. Resumo por sessão (agregado ponderado por OI)

| Grega | 08/12 | 09/12 | Variação |
|---|---:|---:|---:|
| CEX (charm/dia × OI) | -1.067M | -2.984M | +180% |
| Vanna (× OI) | 0.05B | 0.08B | +50% |
| Vomma (× OI) | +3.74e+09 | +4.09e+09 | +9% |
| Color (ΔΓ/dia × OI) | +8.96e+04 | +1.17e+05 | +30% |
| Speed (dΓ/dS × OI) | +5.60e+05 | +1.14e+06 | +105% |

Como ler o sinal: vanna positiva = a exposição a vol cresce quando o spot sobe; vomma positivo = choque de vol aumenta o vega; color é dΓ/dT por dia (negativo = o gamma cresce conforme o vencimento se aproxima, positivo = diminui); speed é dΓ/dS.

## 4. Charm por vencimento (CEX, 09/12)

| Vencimento | T (dias) | CEX |
|---|---:|---:|
| 11 dez W2 | 2 | -2.699M |
| 18 dez Mensal | 9 | -0.228M |
| 23 dez W4 | 14 | -0.008M |
| 30 dez W5 | 21 | -0.002M |
| 15 jan Mensal | 37 | -0.046M |

O charm se concentra no vencimento mais curto porque cresce como 1/√T: o 11 dez responde por ~90% do total. Na sexta (T = 0) ele diverge e deixa de ser confiável.

## 5. Top strikes por grega (09/12)

| Grega | Strikes dominantes |
|---|---|
| Charm (CEX) | K169 -1.223M, K170 -0.895M, K171 -0.765M, K172 -0.085M, K175 -0.080M, K160 +0.073M |
| Vomma | K175 +5.30e+08, K170 +3.60e+08, K171 +3.34e+08, K169 +2.75e+08, K180 +1.86e+08, K160 +1.67e+08 |
| Color | K171 +1.07e+05, K170 +6.70e+04, K169 -5.21e+04, K165 -2.42e+04, K166 -2.03e+04, K164 -1.80e+04 |
| Speed | K169 +4.95e+05, K170 +3.60e+05, K171 +2.65e+05, K168 +4.64e+04, K175 +4.35e+04, K160 -4.09e+04 |

## 6. Região ATM 162–172 (09/12)

| Strike | CEX | Vomma | Color | Speed |
|---:|---:|---:|---:|---:|
| 162 | +0.035M | +4.76e+07 | -2.69e+03 | -1.98e+04 |
| 163 | +0.025M | +2.72e+07 | -4.24e+03 | -1.54e+04 |
| 164 | +0.059M | +2.19e+07 | -1.80e+04 | -3.68e+04 |
| 165 | +0.026M | +6.25e+06 | -2.42e+04 | -2.21e+04 |
| 166 | -0.004M | -2.57e+04 | -2.03e+04 | -5.78e+02 |
| 167 | -0.020M | +6.31e+06 | -1.26e+04 | +9.92e+03 |
| 168 | -0.072M | +4.69e+07 | -1.72e+04 | +4.64e+04 |
| 169 | -1.223M | +2.75e+08 | -5.21e+04 | +4.95e+05 |
| 170 | -0.895M | +3.60e+08 | +6.70e+04 | +3.60e+05 |
| 171 | -0.765M | +3.34e+08 | +1.07e+05 | +2.65e+05 |
| 172 | -0.085M | +1.64e+08 | +4.19e+03 | +3.42e+04 |

## 7. Leitura

- Charm, color e vomma se concentram no mesmo miolo **169–171** — o mesmo cluster dos max pains de curto prazo (170/172).
- O CEX ficou 2.8× mais intenso em um dia (de -1.067M para -2.984M), com 90% no vencimento 11 dez W2: o decaimento de delta do livro é o efeito de curto prazo mais forte.
- Color positivo: o gamma **diminui** conforme o vencimento se aproxima — a amplificação está cedendo, não aumentando.
- Speed mais que dobrou (de +5.60e+05 para +1.14e+06): o perfil de gamma ao redor do spot está mais pontudo.
- Vomma positivo no miolo: um choque de IV aumenta a exposição a vol onde está o OI grande.

## 8. Limitações

- Modelo **europeu**; opções da B3 são americanas e carregam prêmio de exercício antecipado.
- `r = q = 0`; juros e dividendos do período ignorados.
- Unidades de vomma/color/speed **não são R$**: servem para comparar concentração e sinal, não para somar com GEX/DEX.
- Color calculado por diferença finita de 1 dia, não por fórmula fechada.
- Charm e color divergem quando T → 0; não usar no próprio dia do vencimento.
- IV ausente em parte dos contratos (seção 2) e IV ruidosa em séries finas (ex.: 30 dez W5).
