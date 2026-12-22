# Relatório de gregas secundárias

Sessões: **18/12/2026** (spot 162.30) e **21/12/2026** (spot 165.00). Gerado em 22/12/2026 11:28.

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
| 18/12/2026 | 372 | 22% | 80% (122M de 152M) |
| 21/12/2026 | 386 | 80% | 0% (0M de 168M) |

As gregas secundárias só existem para contratos com IV. As pernas sem IV (com ou sem OI) são 43% em 18/12/2026 e 100% em 21/12/2026; a cobertura de OI da tabela mostra o peso que isso tem no agregado — valores ausentes não são preenchidos com zero.

## 3. Disponibilidade das gregas secundárias em 21/12/2026

Em **21/12/2026** nenhum contrato com OI tem IV observada (cobertura 0%; 0M de 168M). Sem IV, as gregas secundárias não podem ser calculadas: os valores ficam **indisponíveis** e não são preenchidos com zero.

Referência histórica de **18/12/2026** (não é 21/12/2026):

| Grega (unidade) | 18/12 |
|---|---:|
| CEX — charm/dia × OI (cotas/dia) | -0.227M |
| Vanna × OI (cotas por 1,00 de σ) | +52.4M |
| Vega × OI (R$ por 1,00 de σ) | +1.49B |
| Vomma × OI (R$ por 1,00 de σ²) | +2.99e+09 |
| Color × OI (gamma/dia) | -7.23e+04 |
| Speed × OI (gamma/R$) | +1.36e+05 |

## 4. Limitações e pendências

- Sem IV observada em 21/12/2026, não há gregas secundárias de 21/12/2026 para reportar.
- Modelo **europeu**; opções da B3 são americanas e podem carregar prêmio de exercício antecipado.
- `r = q = 0`; juros e dividendos do período são ignorados.
- Valores ausentes não são preenchidos com zero.