# Relatório de gregas secundárias

Sessões: **23/12/2026** (spot 164.69) e **28/12/2026** (spot 164.58). Gerado em 28/12/2026 23:10.

Reproduzir: `.venv/bin/python scripts/bova11_greek_secondary.py`

## 1. O que existe nos dados e unidades

| Grega | Origem | Unidade desta versão | Precisa de |
|---|---|---|---|
| Delta, gamma, theta, vega, rho | CSV da B3 | escala do arquivo; vega do fornecedor pendente de confirmação | — |
| Open interest, volume | arquivo ` Volume).csv` | contratos / contratos | — |
| Volatilidade implícita | CSV de fechamento | % ao ano | — |
| **Charm** (dΔ/dT) | modelado BS europeu | cotas por dia (charm_tau/365) | IV, T, spot |
| **Vanna** (∂Δ/∂σ) | modelado BS europeu | cotas por 1,00 de σ (100 p.p.); ×0,01 para 1 p.p. | IV, T, spot |
| **Vega** (∂V/∂σ) | modelado BS europeu | R$ por 1,00 de σ (100 p.p.); ×0,01 para 1 p.p. | IV, T, spot |
| **Vomma** (∂²V/∂σ²) | modelado BS europeu | R$ por (1,00 de σ)² | IV, T, spot |
| **Color** (dΓ/dT) | diferença finita de 1 dia | gamma por dia | IV, T, spot |
| **Speed** (dΓ/dS) | modelado BS europeu | gamma por R$ de spot | IV, T, spot |

Fórmulas em Black-Scholes europeu com `r = q = 0` (mesma convenção do CEX do painel). Vanna e Vega são gregas distintas: Vanna mede ∂Δ/∂σ (em cotas) e Vega mede ∂V/∂σ (em R$). Não somar Vanna com Vega nem tratá-las como a mesma exposição.

## 2. Cobertura

| Sessão | Pernas | Sem IV (com OI) | OI com IV |
|---|---:|---:|---:|
| 23/12/2026 | 390 | 83% | 0% (0M de 189M) |
| 28/12/2026 | 390 | 19% | 88% (166M de 189M) |

As gregas secundárias só existem para contratos com IV. As pernas sem IV (com ou sem OI) são 100% em 23/12/2026 e 32% em 28/12/2026; a cobertura de OI da tabela mostra o peso que isso tem no agregado — valores ausentes não são preenchidos com zero.

Em **23/12/2026** nenhum contrato com OI tem IV observada (cobertura 0%; 0M de 189M). Sem IV, as gregas secundárias dessa sessão ficam **indisponíveis** e não são preenchidas com zero; o resumo abaixo usa apenas 28/12/2026 e não calcula variação.

## 3. Resumo por sessão (agregado modelado ponderado por OI)

| Grega (unidade) | 23/12 | 28/12 | Variação |
|---|---:|---:|---:|
| CEX — charm/dia × OI (cotas/dia) | N/D | -0.149M | — |
| Vanna × OI (cotas por 1,00 de σ) | N/D | +33.8M | — |
| Vega × OI (R$ por 1,00 de σ) | N/D | +1.60B | — |
| Vomma × OI (R$ por 1,00 de σ²) | N/D | +4.32e+09 | — |
| Color × OI (gamma/dia) | N/D | -2.05e+05 | — |
| Speed × OI (gamma/R$) | N/D | +6.36e+04 | — |

Vega modelado em R$ por 1,00 de volatilidade (100 p.p.); para 1 p.p. multiplicar por 0,01. Vanna não é Vega. Como ler o sinal, condicionado ao modelo e mantidos os demais parâmetros: vanna positiva indica delta crescendo quando a vol sobe (∂Δ/∂σ > 0); vomma positiva indica vega crescendo com a vol; color é dΓ/dT por dia (negativo = gamma aumenta com a aproximação do vencimento, positivo = diminui); speed é dΓ/dS. Isso não identifica posição de dealer nem prevê direção do spot.

## 4. Charm por vencimento (CEX, 28/12/2026)

| Vencimento | T (dias) | CEX (cotas/dia) |
|---|---:|---:|
| 30 dez W5 (30/12/2026) | 2 | +0.013M |
| 8 jan W1 (08/01/2027) | 11 | -0.069M |
| 15 jan Mensal (15/01/2027) | 18 | -0.081M |
| 22 jan W3 (22/01/2027) | 25 | -0.000M |
| 19 fev Mensal (19/02/2027) | 53 | -0.011M |

O maior |CEX| está em **15 jan Mensal (15/01/2027)** (T = 18 dias), com 47% da soma dos módulos por vencimento. A magnitude depende do OI com IV de cada série — não só de T — e no próprio dia do vencimento (T = 0) o charm diverge e deixa de ser confiável.

## 5. Top strikes por grega (28/12/2026)

| Grega | Strikes dominantes |
|---|---|
| Charm (CEX, cotas/dia) | K167 -0.151M, K163 +0.142M, K165 -0.062M, K168 -0.054M, K170 -0.051M, K175 -0.043M |
| Vanna (cotas/1,00 σ) | K167 +19.5M, K163 -17.7M, K170 +11.2M, K168 +9.1M, K175 +9.1M, K160 -6.9M |
| Vega (R$/1,00 σ) | K165 +306.57M, K163 +209.01M, K167 +208.62M, K168 +104.12M, K170 +102.59M, K160 +78.78M |
| Vomma (R$/1,00 σ²) | K175 +5.13e+08, K170 +3.47e+08, K167 +2.78e+08, K163 +2.14e+08, K150 +1.89e+08, K160 +1.86e+08 |
| Color (gamma/dia) | K165 -1.12e+05, K163 -6.43e+04, K167 -3.73e+04, K164 -2.06e+04, K166 -9.63e+03, K175 +6.57e+03 |
| Speed (gamma/R$) | K163 -2.03e+05, K167 +1.37e+05, K165 +5.80e+04, K168 +4.84e+04, K170 +4.54e+04, K166 +3.75e+04 |

## 6. Região em torno do spot (157–173, 28/12/2026)

| Strike | CEX (cotas/dia) | Vanna (cotas/1,00 σ) | Vega (R$/1,00 σ) | Vomma (R$/1,00 σ²) | Color (gamma/dia) | Speed (gamma/R$) |
|---:|---:|---:|---:|---:|---:|---:|
| 157 | +0.009M | -1.4M | +12.24M | +5.69e+07 | +1.13e+03 | -6.02e+03 |
| 158 | +0.022M | -4.0M | +35.33M | +1.79e+08 | +3.37e+03 | -2.14e+04 |
| 159 | +0.016M | -2.3M | +19.61M | +8.56e+07 | +1.66e+03 | -1.38e+04 |
| 160 | +0.041M | -6.9M | +78.78M | +1.86e+08 | -1.77e+03 | -3.43e+04 |
| 161 | +0.026M | -3.2M | +38.08M | +7.97e+07 | +1.33e+03 | -2.86e+04 |
| 162 | +0.027M | -2.4M | +46.87M | +3.88e+07 | -4.55e+02 | -2.87e+04 |
| 163 | +0.142M | -17.7M | +209.01M | +2.14e+08 | -6.43e+04 | -2.03e+05 |
| 164 | +0.015M | -7.36e+05 | +56.85M | +2.82e+06 | -2.06e+04 | -1.60e+04 |
| 165 | -0.062M | +6.8M | +306.57M | +1.55e+07 | -1.12e+05 | +5.80e+04 |
| 166 | -0.031M | +2.2M | +53.35M | +1.79e+07 | -9.63e+03 | +3.75e+04 |
| 167 | -0.151M | +19.5M | +208.62M | +2.78e+08 | -3.73e+04 | +1.37e+05 |
| 168 | -0.054M | +9.1M | +104.12M | +1.78e+08 | -1.23e+03 | +4.84e+04 |
| 169 | -0.035M | +6.3M | +61.75M | +1.57e+08 | +1.50e+03 | +3.01e+04 |
| 170 | -0.051M | +11.2M | +102.59M | +3.47e+08 | +2.72e+03 | +4.54e+04 |
| 171 | -0.010M | +2.1M | +18.72M | +7.55e+07 | +1.50e+03 | +8.26e+03 |
| 172 | -0.007M | +1.7M | +10.64M | +7.08e+07 | +3.17e+02 | +6.39e+03 |
| 173 | -0.010M | +1.5M | +9.29M | +6.98e+07 | +2.14e+03 | +6.33e+03 |

## 7. Leitura condicionada ao modelo

- No modelo, color (dΓ/dT) concentra-se em K165 (-1.12e+05), K163 (-6.43e+04), K167 (-3.73e+04); charm (CEX) em K167 (-0.151M), K163 (+0.142M), K165 (-0.062M) — o miolo em volta do spot 164.58. São sensibilidades condicionais, não fluxo observado.
- O CEX estava indisponível em 23/12/2026 (sem IV observada) e é -0.149M em 28/12/2026; o maior módulo por vencimento é **15 jan Mensal (15/01/2027)** (47% da soma dos módulos). Charm é o decaimento de delta do livro por dia no modelo e é ponderado pelo OI com IV, não apenas pelo prazo.
- Color agregado negativo: sob o modelo, o gamma cresceria com a aproximação do vencimento mantidos spot e IV. Não é previsão de movimento nem garantia de realização.
- Vomma agregado positivo (+4.32e+09) no miolo: no modelo, um choque de IV aumentaria a sensibilidade de vega onde está o OI com IV, condicionado aos demais parâmetros.

## 8. Limitações e pendências

- Modelo **europeu**; opções da B3 são americanas e podem carregar prêmio de exercício antecipado.
- `r = q = 0`; juros e dividendos do período são ignorados.
- Unidades explícitas: Vanna em cotas por 1,00 de σ (100 p.p.); Vega em R$ por 1,00 de σ (100 p.p.); Charm/CEX em cotas por dia; Theta diário em R$/dia quando usado no painel. Para 1 p.p., multiplicar Vanna ou Vega por 0,01. A escala do vega do CSV B3 precisa ser confirmada com o fornecedor antes de rotular ou alterar cortes.
- Vomma, color e speed não são R$ somáveis a GEX/DEX/TEX; servem para concentração e sinal no modelo.
- Color calculado por diferença finita de 1 dia, não por fórmula fechada.
- Charm e color divergem quando T → 0; não usar no próprio dia do vencimento.
- IV ausente em parte dos contratos (seção 2) e IV ruidosa em séries finas (ex.: 30 dez W5). Sem IV, a grega secundária fica indisponível e não entra no agregado.
- Nenhuma posição de dealer, intenção ou relação causal é observada nos CSVs.