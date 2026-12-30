# Relatório de gregas secundárias

Sessões: **28/12/2026** (spot 164.58) e **29/12/2026** (spot 165.86). Gerado em 29/12/2026 22:22.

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
| 28/12/2026 | 390 | 19% | 88% (166M de 189M) |
| 29/12/2026 | 392 | 21% | 90% (173M de 191M) |

As gregas secundárias só existem para contratos com IV. As pernas sem IV (com ou sem OI) são 32% em 28/12/2026 e 32% em 29/12/2026; a cobertura de OI da tabela mostra o peso que isso tem no agregado — valores ausentes não são preenchidos com zero.

## 3. Resumo por sessão (agregado modelado ponderado por OI)

| Grega (unidade) | 28/12 | 29/12 | Variação |
|---|---:|---:|---:|
| CEX — charm/dia × OI (cotas/dia) | -0.149M | +0.222M | -250% |
| Vanna × OI (cotas por 1,00 de σ) | +33.8M | +3.1M | -91% |
| Vega × OI (R$ por 1,00 de σ) | +1.60B | +1.69B | +6% |
| Vomma × OI (R$ por 1,00 de σ²) | +4.32e+09 | +4.22e+09 | -2% |
| Color × OI (gamma/dia) | -2.05e+05 | -1.87e+05 | -9% |
| Speed × OI (gamma/R$) | +6.36e+04 | -1.87e+05 | -394% |

Vega modelado em R$ por 1,00 de volatilidade (100 p.p.); para 1 p.p. multiplicar por 0,01. Vanna não é Vega. Como ler o sinal, condicionado ao modelo e mantidos os demais parâmetros: vanna positiva indica delta crescendo quando a vol sobe (∂Δ/∂σ > 0); vomma positiva indica vega crescendo com a vol; color é dΓ/dT por dia (negativo = gamma aumenta com a aproximação do vencimento, positivo = diminui); speed é dΓ/dS. Isso não identifica posição de dealer nem prevê direção do spot.

## 4. Charm por vencimento (CEX, 29/12/2026)

| Vencimento | T (dias) | CEX (cotas/dia) |
|---|---:|---:|
| 30 dez W5 (30/12/2026) | 1 | +0.124M |
| 8 jan W1 (08/01/2027) | 10 | +0.155M |
| 15 jan Mensal (15/01/2027) | 17 | -0.049M |
| 22 jan W3 (22/01/2027) | 24 | +0.000M |
| 19 fev Mensal (19/02/2027) | 52 | -0.009M |

O maior |CEX| está em **8 jan W1 (08/01/2027)** (T = 10 dias), com 46% da soma dos módulos por vencimento. A magnitude depende do OI com IV de cada série — não só de T — e no próprio dia do vencimento (T = 0) o charm diverge e deixa de ser confiável.

## 5. Top strikes por grega (29/12/2026)

| Grega | Strikes dominantes |
|---|---|
| Charm (CEX, cotas/dia) | K163 +0.223M, K165 +0.135M, K167 -0.129M, K170 -0.080M, K168 -0.077M, K164 +0.069M |
| Vanna (cotas/1,00 σ) | K163 -19.1M, K170 +14.8M, K167 +10.7M, K175 +10.0M, K165 -9.7M, K160 -8.2M |
| Vega (R$/1,00 σ) | K165 +290.84M, K167 +218.80M, K163 +184.49M, K170 +161.45M, K168 +112.08M, K160 +81.28M |
| Vomma (R$/1,00 σ²) | K175 +4.82e+08, K170 +3.40e+08, K163 +3.12e+08, K160 +2.59e+08, K150 +2.05e+08, K180 +1.89e+08 |
| Color (gamma/dia) | K165 -1.16e+05, K167 -7.59e+04, K166 -5.36e+04, K163 -1.63e+04, K169 +8.27e+03, K175 +7.72e+03 |
| Speed (gamma/R$) | K163 -1.89e+05, K165 -1.59e+05, K167 +9.50e+04, K168 +6.54e+04, K164 -6.52e+04, K170 +6.29e+04 |

## 6. Região em torno do spot (158–174, 29/12/2026)

| Strike | CEX (cotas/dia) | Vanna (cotas/1,00 σ) | Vega (R$/1,00 σ) | Vomma (R$/1,00 σ²) | Color (gamma/dia) | Speed (gamma/R$) |
|---:|---:|---:|---:|---:|---:|---:|
| 158 | +0.026M | -4.1M | +37.65M | +1.65e+08 | +4.77e+03 | -1.60e+04 |
| 159 | +0.019M | -2.0M | +19.12M | +7.34e+07 | +2.28e+03 | -9.25e+03 |
| 160 | +0.065M | -8.2M | +81.28M | +2.59e+08 | +2.81e+03 | -3.80e+04 |
| 161 | +0.038M | -2.9M | +36.00M | +7.63e+07 | +3.36e+03 | -1.80e+04 |
| 162 | +0.030M | -2.7M | +44.07M | +5.87e+07 | +4.31e+03 | -1.95e+04 |
| 163 | +0.223M | -19.1M | +184.49M | +3.12e+08 | -1.63e+04 | -1.89e+05 |
| 164 | +0.069M | -2.4M | +58.45M | +2.70e+07 | -1.44e+03 | -6.52e+04 |
| 165 | +0.135M | -9.7M | +290.84M | +5.26e+07 | -1.16e+05 | -1.59e+05 |
| 166 | -0.014M | +4.61e+05 | +55.40M | +5.12e+04 | -5.36e+04 | +1.33e+04 |
| 167 | -0.129M | +10.7M | +218.80M | +6.56e+07 | -7.59e+04 | +9.50e+04 |
| 168 | -0.077M | +6.8M | +112.08M | +8.07e+07 | -2.73e+03 | +6.54e+04 |
| 169 | -0.037M | +4.1M | +55.26M | +7.09e+07 | +8.27e+03 | +3.05e+04 |
| 170 | -0.080M | +14.8M | +161.45M | +3.40e+08 | +2.27e+03 | +6.29e+04 |
| 171 | -0.011M | +2.0M | +22.31M | +5.48e+07 | +3.33e+03 | +8.16e+03 |
| 172 | -0.008M | +1.8M | +15.82M | +5.83e+07 | -1.98e+02 | +6.25e+03 |
| 173 | -0.011M | +1.5M | +10.54M | +5.72e+07 | +4.69e+03 | +6.79e+03 |
| 174 | -0.012M | +1.8M | +12.44M | +7.63e+07 | +5.02e+03 | +7.25e+03 |

## 7. Leitura condicionada ao modelo

- No modelo, color (dΓ/dT) concentra-se em K165 (-1.16e+05), K167 (-7.59e+04), K166 (-5.36e+04); charm (CEX) em K163 (+0.223M), K165 (+0.135M), K167 (-0.129M) — o miolo em volta do spot 165.86. São sensibilidades condicionais, não fluxo observado.
- O CEX passou de -0.149M para +0.222M; o maior módulo por vencimento é **8 jan W1 (08/01/2027)** (46% da soma dos módulos). Charm é o decaimento de delta do livro por dia no modelo e é ponderado pelo OI com IV, não apenas pelo prazo.
- Color agregado negativo: sob o modelo, o gamma cresceria com a aproximação do vencimento mantidos spot e IV. Não é previsão de movimento nem garantia de realização.
- Speed mais que dobrou em módulo (de +6.36e+04 para -1.87e+05): sob o modelo, o perfil de gamma ao redor do spot ficou mais pontudo. A medida depende de IV, OI e T e não identifica posição de participantes.
- Vomma agregado positivo (+4.22e+09) no miolo: no modelo, um choque de IV aumentaria a sensibilidade de vega onde está o OI com IV, condicionado aos demais parâmetros.

## 8. Limitações e pendências

- Modelo **europeu**; opções da B3 são americanas e podem carregar prêmio de exercício antecipado.
- `r = q = 0`; juros e dividendos do período são ignorados.
- Unidades explícitas: Vanna em cotas por 1,00 de σ (100 p.p.); Vega em R$ por 1,00 de σ (100 p.p.); Charm/CEX em cotas por dia; Theta diário em R$/dia quando usado no painel. Para 1 p.p., multiplicar Vanna ou Vega por 0,01. A escala do vega do CSV B3 precisa ser confirmada com o fornecedor antes de rotular ou alterar cortes.
- Vomma, color e speed não são R$ somáveis a GEX/DEX/TEX; servem para concentração e sinal no modelo.
- Color calculado por diferença finita de 1 dia, não por fórmula fechada.
- Charm e color divergem quando T → 0; não usar no próprio dia do vencimento.
- IV ausente em parte dos contratos (seção 2) e IV ruidosa em séries finas (ex.: 30 dez W5). Sem IV, a grega secundária fica indisponível e não entra no agregado.
- Nenhuma posição de dealer, intenção ou relação causal é observada nos CSVs.