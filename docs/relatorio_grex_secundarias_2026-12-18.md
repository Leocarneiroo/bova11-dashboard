# Relatório de gregas secundárias

Sessões: **17/12/2026** (spot 162.69) e **18/12/2026** (spot 162.30). Gerado em 21/12/2026 00:04.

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
| 17/12/2026 | 386 | 57% | 59% (127M de 214M) |
| 18/12/2026 | 372 | 22% | 80% (122M de 152M) |

As gregas secundárias só existem para contratos com IV. As pernas sem IV (com ou sem OI) são 66% em 17/12/2026 e 43% em 18/12/2026; a cobertura de OI da tabela mostra o peso que isso tem no agregado — valores ausentes não são preenchidos com zero.

## 3. Resumo por sessão (agregado modelado ponderado por OI)

| Grega (unidade) | 17/12 | 18/12 | Variação |
|---|---:|---:|---:|
| CEX — charm/dia × OI (cotas/dia) | -1.460M | -0.227M | -84% |
| Vanna × OI (cotas por 1,00 de σ) | +21.7M | +52.4M | +142% |
| Vega × OI (R$ por 1,00 de σ) | +597.26M | +1.49B | +150% |
| Vomma × OI (R$ por 1,00 de σ²) | +2.47e+09 | +2.99e+09 | +21% |
| Color × OI (gamma/dia) | +3.41e+05 | -7.23e+04 | -121% |
| Speed × OI (gamma/R$) | +1.30e+05 | +1.36e+05 | +5% |

Vega modelado em R$ por 1,00 de volatilidade (100 p.p.); para 1 p.p. multiplicar por 0,01. Vanna não é Vega. Como ler o sinal, condicionado ao modelo e mantidos os demais parâmetros: vanna positiva indica delta crescendo quando a vol sobe (∂Δ/∂σ > 0); vomma positiva indica vega crescendo com a vol; color é dΓ/dT por dia (negativo = gamma aumenta com a aproximação do vencimento, positivo = diminui); speed é dΓ/dS. Isso não identifica posição de dealer nem prevê direção do spot.

## 4. Charm por vencimento (CEX, 18/12/2026)

| Vencimento | T (dias) | CEX (cotas/dia) |
|---|---:|---:|
| 23 dez W4 (23/12/2026) | 5 | -0.023M |
| 30 dez W5 (30/12/2026) | 12 | -0.010M |
| 8 jan W1 (08/01/2027) | 21 | -0.136M |
| 15 jan Mensal (15/01/2027) | 28 | -0.058M |
| 22 jan W3 (22/01/2027) | 35 | -0.000M |

O maior |CEX| está em **8 jan W1 (08/01/2027)** (T = 21 dias), com 60% da soma dos módulos por vencimento. A magnitude depende do OI com IV de cada série — não só de T — e no próprio dia do vencimento (T = 0) o charm diverge e deixa de ser confiável.

## 5. Top strikes por grega (18/12/2026)

| Grega | Strikes dominantes |
|---|---|
| Charm (CEX, cotas/dia) | K165 -0.103M, K167 -0.056M, K170 -0.033M, K175 -0.027M, K168 -0.024M, K163 -0.021M |
| Vanna (cotas/1,00 σ) | K165 +20.6M, K167 +10.2M, K170 +7.0M, K175 +7.0M, K168 +5.2M, K163 +4.5M |
| Vega (R$/1,00 σ) | K165 +362.51M, K163 +282.21M, K167 +133.00M, K160 +89.54M, K170 +65.48M, K168 +63.07M |
| Vomma (R$/1,00 σ²) | K175 +4.18e+08, K165 +2.91e+08, K170 +2.62e+08, K167 +2.24e+08, K150 +1.49e+08, K168 +1.43e+08 |
| Color (gamma/dia) | K165 -2.76e+04, K163 -2.37e+04, K167 -6.23e+03, K160 -5.39e+03, K162 -5.10e+03, K161 -4.25e+03 |
| Speed (gamma/R$) | K165 +7.03e+04, K167 +3.07e+04, K170 +1.93e+04, K175 +1.64e+04, K168 +1.36e+04, K160 -1.08e+04 |

## 6. Região em torno do spot (154–170, 18/12/2026)

| Strike | CEX (cotas/dia) | Vanna (cotas/1,00 σ) | Vega (R$/1,00 σ) | Vomma (R$/1,00 σ²) | Color (gamma/dia) | Speed (gamma/R$) |
|---:|---:|---:|---:|---:|---:|---:|
| 154 | +0.013M | -1.2M | +12.92M | +4.40e+07 | +2.78e+02 | -4.50e+03 |
| 155 | +0.010M | -1.9M | +23.95M | +6.56e+07 | -3.33e+02 | -5.49e+03 |
| 156 | +0.007M | -1.1M | +15.93M | +3.48e+07 | -3.56e+02 | -3.86e+03 |
| 157 | +0.012M | -1.5M | +21.35M | +3.75e+07 | -8.79e+02 | -6.11e+03 |
| 158 | +0.008M | -1.4M | +27.50M | +3.11e+07 | -1.17e+03 | -5.16e+03 |
| 159 | +0.010M | -1.0M | +24.99M | +1.61e+07 | -2.39e+03 | -4.63e+03 |
| 160 | +0.014M | -2.5M | +89.54M | +3.11e+07 | -5.39e+03 | -1.08e+04 |
| 161 | +0.006M | -5.63e+05 | +29.22M | +4.01e+06 | -4.25e+03 | -4.32e+03 |
| 162 | +0.001M | -7.62e+04 | +37.29M | +1.58e+05 | -5.10e+03 | -2.17e+03 |
| 163 | -0.021M | +4.5M | +282.21M | +1.25e+07 | -2.37e+04 | +4.14e+03 |
| 164 | -0.008M | +1.2M | +34.52M | +9.57e+06 | -3.72e+03 | +4.75e+03 |
| 165 | -0.103M | +20.6M | +362.51M | +2.91e+08 | -2.76e+04 | +7.03e+04 |
| 166 | -0.011M | +2.0M | +33.08M | +3.63e+07 | -1.85e+03 | +5.88e+03 |
| 167 | -0.056M | +10.2M | +133.00M | +2.24e+08 | -6.23e+03 | +3.07e+04 |
| 168 | -0.024M | +5.2M | +63.07M | +1.43e+08 | -1.73e+03 | +1.36e+04 |
| 169 | -0.017M | +3.1M | +30.74M | +9.79e+07 | +1.37e+02 | +9.50e+03 |
| 170 | -0.033M | +7.0M | +65.48M | +2.62e+08 | +8.01e+02 | +1.93e+04 |

## 7. Leitura condicionada ao modelo

- No modelo, color (dΓ/dT) concentra-se em K165 (-2.76e+04), K163 (-2.37e+04), K167 (-6.23e+03); charm (CEX) em K165 (-0.103M), K167 (-0.056M), K170 (-0.033M) — o miolo em volta do spot 162.30. São sensibilidades condicionais, não fluxo observado.
- O CEX recuou para 16% do valor anterior em módulo entre as sessões (de -1.460M para -0.227M); o maior módulo por vencimento é **8 jan W1 (08/01/2027)** (60% da soma dos módulos). Charm é o decaimento de delta do livro por dia no modelo e é ponderado pelo OI com IV, não apenas pelo prazo.
- Color agregado negativo: sob o modelo, o gamma cresceria com a aproximação do vencimento mantidos spot e IV. Não é previsão de movimento nem garantia de realização.
- Speed variou (de +1.30e+05 para +1.36e+05): sob o modelo, o perfil de gamma ao redor do spot ficou mais pontudo. A medida depende de IV, OI e T e não identifica posição de participantes.
- Vomma agregado positivo (+2.99e+09) no miolo: no modelo, um choque de IV aumentaria a sensibilidade de vega onde está o OI com IV, condicionado aos demais parâmetros.

## 8. Limitações e pendências

- Modelo **europeu**; opções da B3 são americanas e podem carregar prêmio de exercício antecipado.
- `r = q = 0`; juros e dividendos do período são ignorados.
- Unidades explícitas: Vanna em cotas por 1,00 de σ (100 p.p.); Vega em R$ por 1,00 de σ (100 p.p.); Charm/CEX em cotas por dia; Theta diário em R$/dia quando usado no painel. Para 1 p.p., multiplicar Vanna ou Vega por 0,01. A escala do vega do CSV B3 precisa ser confirmada com o fornecedor antes de rotular ou alterar cortes.
- Vomma, color e speed não são R$ somáveis a GEX/DEX/TEX; servem para concentração e sinal no modelo.
- Color calculado por diferença finita de 1 dia, não por fórmula fechada.
- Charm e color divergem quando T → 0; não usar no próprio dia do vencimento.
- IV ausente em parte dos contratos (seção 2) e IV ruidosa em séries finas (ex.: 30 dez W5). Sem IV, a grega secundária fica indisponível e não entra no agregado.
- Nenhuma posição de dealer, intenção ou relação causal é observada nos CSVs.