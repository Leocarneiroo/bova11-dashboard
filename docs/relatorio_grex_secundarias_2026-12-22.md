# Relatório de gregas secundárias

Sessões: **21/12/2026** (spot 165.00) e **22/12/2026** (spot 163.16). Gerado em 23/12/2026 12:15.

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
| 21/12/2026 | 386 | 80% | 0% (0M de 168M) |
| 22/12/2026 | 380 | 24% | 79% (131M de 166M) |

As gregas secundárias só existem para contratos com IV. As pernas sem IV (com ou sem OI) são 100% em 21/12/2026 e 41% em 22/12/2026; a cobertura de OI da tabela mostra o peso que isso tem no agregado — valores ausentes não são preenchidos com zero.

Em **21/12/2026** nenhum contrato com OI tem IV observada (cobertura 0%; 0M de 168M). Sem IV, as gregas secundárias dessa sessão ficam **indisponíveis** e não são preenchidas com zero; o resumo abaixo usa apenas 22/12/2026 e não calcula variação.

## 3. Resumo por sessão (agregado modelado ponderado por OI)

| Grega (unidade) | 21/12 | 22/12 | Variação |
|---|---:|---:|---:|
| CEX — charm/dia × OI (cotas/dia) | N/D | -0.172M | — |
| Vanna × OI (cotas por 1,00 de σ) | N/D | +41.6M | — |
| Vega × OI (R$ por 1,00 de σ) | N/D | +1.39B | — |
| Vomma × OI (R$ por 1,00 de σ²) | N/D | +2.79e+09 | — |
| Color × OI (gamma/dia) | N/D | -1.07e+05 | — |
| Speed × OI (gamma/R$) | N/D | +1.23e+05 | — |

Vega modelado em R$ por 1,00 de volatilidade (100 p.p.); para 1 p.p. multiplicar por 0,01. Vanna não é Vega. Como ler o sinal, condicionado ao modelo e mantidos os demais parâmetros: vanna positiva indica delta crescendo quando a vol sobe (∂Δ/∂σ > 0); vomma positiva indica vega crescendo com a vol; color é dΓ/dT por dia (negativo = gamma aumenta com a aproximação do vencimento, positivo = diminui); speed é dΓ/dS. Isso não identifica posição de dealer nem prevê direção do spot.

## 4. Charm por vencimento (CEX, 22/12/2026)

| Vencimento | T (dias) | CEX (cotas/dia) |
|---|---:|---:|
| 23 dez W4 (23/12/2026) | 1 | +0.023M |
| 30 dez W5 (30/12/2026) | 8 | -0.009M |
| 8 jan W1 (08/01/2027) | 17 | -0.129M |
| 15 jan Mensal (15/01/2027) | 24 | -0.057M |
| 22 jan W3 (22/01/2027) | 31 | +0.000M |

O maior |CEX| está em **8 jan W1 (08/01/2027)** (T = 17 dias), com 59% da soma dos módulos por vencimento. A magnitude depende do OI com IV de cada série — não só de T — e no próprio dia do vencimento (T = 0) o charm diverge e deixa de ser confiável.

## 5. Top strikes por grega (22/12/2026)

| Grega | Strikes dominantes |
|---|---|
| Charm (CEX, cotas/dia) | K165 -0.154M, K167 -0.084M, K162 +0.082M, K161 +0.064M, K164 -0.064M, K160 +0.064M |
| Vanna (cotas/1,00 σ) | K165 +24.0M, K175 +8.0M, K167 +7.2M, K170 +6.9M, K160 -4.0M, K168 +3.8M |
| Vega (R$/1,00 σ) | K165 +326.13M, K163 +260.02M, K167 +119.36M, K170 +80.32M, K160 +78.50M, K168 +61.03M |
| Vomma (R$/1,00 σ²) | K175 +4.23e+08, K165 +3.41e+08, K170 +2.05e+08, K150 +1.75e+08, K167 +1.12e+08, K180 +1.06e+08 |
| Color (gamma/dia) | K163 -7.99e+04, K165 -4.46e+04, K164 -3.86e+04, K162 -3.37e+04, K169 +9.25e+03, K159 +7.48e+03 |
| Speed (gamma/R$) | K165 +1.67e+05, K162 -5.23e+04, K164 +4.84e+04, K161 -4.64e+04, K167 +3.58e+04, K160 -3.53e+04 |

## 6. Região em torno do spot (155–171, 22/12/2026)

| Strike | CEX (cotas/dia) | Vanna (cotas/1,00 σ) | Vega (R$/1,00 σ) | Vomma (R$/1,00 σ²) | Color (gamma/dia) | Speed (gamma/R$) |
|---:|---:|---:|---:|---:|---:|---:|
| 155 | +0.014M | -1.8M | +21.55M | +7.12e+07 | +2.57e+03 | -6.41e+03 |
| 156 | +0.015M | -1.1M | +14.51M | +3.97e+07 | +5.87e+03 | -5.82e+03 |
| 157 | +0.019M | -1.7M | +16.68M | +5.70e+07 | +6.20e+03 | -9.42e+03 |
| 158 | +0.017M | -1.8M | +25.82M | +4.98e+07 | +3.59e+03 | -9.60e+03 |
| 159 | +0.048M | -1.9M | +21.71M | +4.44e+07 | +7.48e+03 | -2.03e+04 |
| 160 | +0.064M | -4.0M | +78.50M | +7.56e+07 | +4.38e+03 | -3.53e+04 |
| 161 | +0.064M | -1.7M | +28.19M | +2.30e+07 | +3.10e+02 | -4.64e+04 |
| 162 | +0.082M | -1.5M | +35.94M | +1.06e+07 | -3.37e+04 | -5.23e+04 |
| 163 | +0.013M | -5.74e+05 | +260.02M | +9.01e+05 | -7.99e+04 | -3.39e+04 |
| 164 | -0.064M | +1.5M | +37.34M | +7.85e+06 | -3.86e+04 | +4.84e+04 |
| 165 | -0.154M | +24.0M | +326.13M | +3.41e+08 | -4.46e+04 | +1.67e+05 |
| 166 | -0.032M | +9.65e+05 | +18.62M | +1.13e+07 | +6.03e+03 | +1.99e+04 |
| 167 | -0.084M | +7.2M | +119.36M | +1.12e+08 | +3.41e+03 | +3.58e+04 |
| 168 | -0.061M | +3.8M | +61.03M | +7.65e+07 | -2.98e+03 | +1.28e+04 |
| 169 | -0.025M | +2.4M | +30.53M | +6.06e+07 | +9.25e+03 | +1.09e+04 |
| 170 | -0.041M | +6.9M | +80.32M | +2.05e+08 | +7.07e+03 | +1.93e+04 |
| 171 | -0.013M | +1.5M | +13.22M | +5.31e+07 | +5.15e+03 | +5.91e+03 |

## 7. Leitura condicionada ao modelo

- No modelo, color (dΓ/dT) concentra-se em K163 (-7.99e+04), K165 (-4.46e+04), K164 (-3.86e+04); charm (CEX) em K165 (-0.154M), K167 (-0.084M), K162 (+0.082M) — o miolo em volta do spot 163.16. São sensibilidades condicionais, não fluxo observado.
- O CEX estava indisponível em 21/12/2026 (sem IV observada) e é -0.172M em 22/12/2026; o maior módulo por vencimento é **8 jan W1 (08/01/2027)** (59% da soma dos módulos). Charm é o decaimento de delta do livro por dia no modelo e é ponderado pelo OI com IV, não apenas pelo prazo.
- Color agregado negativo: sob o modelo, o gamma cresceria com a aproximação do vencimento mantidos spot e IV. Não é previsão de movimento nem garantia de realização.
- Vomma agregado positivo (+2.79e+09) no miolo: no modelo, um choque de IV aumentaria a sensibilidade de vega onde está o OI com IV, condicionado aos demais parâmetros.

## 8. Limitações e pendências

- Modelo **europeu**; opções da B3 são americanas e podem carregar prêmio de exercício antecipado.
- `r = q = 0`; juros e dividendos do período são ignorados.
- Unidades explícitas: Vanna em cotas por 1,00 de σ (100 p.p.); Vega em R$ por 1,00 de σ (100 p.p.); Charm/CEX em cotas por dia; Theta diário em R$/dia quando usado no painel. Para 1 p.p., multiplicar Vanna ou Vega por 0,01. A escala do vega do CSV B3 precisa ser confirmada com o fornecedor antes de rotular ou alterar cortes.
- Vomma, color e speed não são R$ somáveis a GEX/DEX/TEX; servem para concentração e sinal no modelo.
- Color calculado por diferença finita de 1 dia, não por fórmula fechada.
- Charm e color divergem quando T → 0; não usar no próprio dia do vencimento.
- IV ausente em parte dos contratos (seção 2) e IV ruidosa em séries finas (ex.: 30 dez W5). Sem IV, a grega secundária fica indisponível e não entra no agregado.
- Nenhuma posição de dealer, intenção ou relação causal é observada nos CSVs.