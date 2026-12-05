# Inventário dos modelos preditivos testados

Gerado em 05/12/2026 · consolida os relatórios `backtest_skew_vs_spot`,
`backtest_skew_atm`, `analise_threshold_skew_atm`, `modelo_direcional`,
`modelo_lados` e `porque_acerto_nao_e_pnl`.

## Resumo em uma tabela

| Família | Modelos | Janela | Melhor resultado | Veredito |
|---|---|---:|---|---|
| Sinal do skew | 5 variantes (faixa, ATM interp., ATM vizinho, frente, mediana) | 146 dias | 57,5% / 40,9% no ATM | sem vantagem |
| Sinal do skew + filtro de magnitude | 6 thresholds × 2 definições | 146 dias | 87,5% em 8 ops (≥10 pp) | amostra pequena |
| Univariados | 55 features, regra de tercil | 148 dias | 69,4% (VEX, tercil) | regime, não direção |
| Regras de regime | 10 regras walk-forward | 88 dias OOS | 74,1% (6,4 ops/mês) | acurácia sobe, P&L cai |
| Multivariado | 1 regressão logística (39 features) | 88 dias OOS | 47,5% | perde para o sempre-short |
| Não lineares | 5 (logística padronizada, GB, RF) | 88 dias OOS | 59,1% (GB) | perdem para o sempre-short |
| Magnitude | GEX (sinal) | 148 dias | +43% de movimento | único estável |
| Divisão por lado | 2 modelos × 2 lados | 84 dias | 62,9% (lado da queda) | alta é o lado fraco |

## 1. Sinal do skew (a regra original)

Regra: `skew > 0` prevê queda; `skew < 0` prevê alta; preço close-to-close.
Todos foram testados com os mesmos 146 pregões e a mesma medição.

| Variante do skew | Queda | Alta | Geral |
|---|---:|---:|---:|
| Faixa 148–188 (média entre vencimentos) | 56,2% (54/96) | 38,0% (19/50) | 50,0% |
| ATM interpolado | 57,5% (46/80) | 40,9% (27/66) | 50,0% |
| ATM no strike mais próximo | 55,4% (46/83) | 38,1% (24/63) | 47,9% |
| ATM só do vencimento mais próximo | 56,5% (39/69) | 40,3% (31/77) | 47,9% |
| ATM mediana entre vencimentos | 53,5% (53/99) | 31,9% (15/47) | 46,6% |
| Voto majoritário por vencimento | — | — | 52,8% (76/144) |

Nenhuma variante passou de 57,5%, e todas ficaram abaixo da taxa-base de 58,2%
de quedas.

## 2. Skew como filtro de magnitude

| Filtro | Ops | Acerto | Retorno total |
|---|---:|---:|---:|
| \|skew ATM\| ≥ 3 pp | 36 | 52,8% | +21,2% |
| \|skew ATM\| ≥ 5 pp | 20 | 50,0% | +13,0% |
| \|skew ATM\| ≥ 7 pp | 13 | 69,2% | +15,0% |
| \|skew ATM\| ≥ 10 pp | 8 | **87,5%** | +17,7% |
| \|skew ATM\| ≥ 15 pp | 4 | 100,0% | +2,7% |
| \|skew faixa\| ≥ 10 pp | 16 | 62,5% | +0,7% |

A acurácia sobe com o corte porque a amostra despenca. O mesmo threshold na
faixa entrega 62,5%, e 82% do P&L do recorte ATM vem de um único dia (23/10).

## 3. Modelos univariados (55 features)

Cada feature virou um modelo: quando está no terço superior, aposta na direção
do sinal da correlação. Os melhores:

| Feature | rho | Acerto no tercil | Estabilidade (1ª/2ª metade) | ops/mês |
|---|---:|---:|---|---:|
| `vex` | −0,164 | 69,4% | 68% / 72% | 7,0 |
| `front_iv` | +0,180 | 56,2% | 68% / 46% | 6,9 |
| `oi_total` | −0,144 | 59,2% | 60% / 64% | 7,0 |
| `front_oi` | −0,125 | 65,3% | 64% / 64% | 7,0 |
| `iv_atm` | +0,153 | 54,2% | 68% / 42% | 6,9 |
| `skew_148_188` | −0,085 | 64,6% | 64% / 74% | 7,0 |

As features com melhor acurácia (`vex`, `oi_total`, `front_oi`) medem o mesmo
regime calmo. Nenhuma sobrevive à correção para 55 testes.

## 4. Regras de regime (walk-forward, 88 dias fora da amostra)

| Regra | Ops | ops/mês | Acerto | P&L |
|---|---:|---:|---:|---:|
| Sempre short (baseline) | 88 | 21,0 | 61,4% | +12,1% |
| Short se IV < mediana (60d) | 38 | 9,1 | 63,2% | +2,2% |
| Short se IV < mediana e dist_ma5 < +1% | 29 | 6,9 | 58,6% | −1,7% |
| Long se IV > mediana | 48 | 11,5 | 39,6% | −10,2% |
| Short se GEX < 0 | 34 | 8,1 | 58,8% | +16,2% |
| Short se skew 148–188 > mediana (60d) | 48 | 11,5 | 62,5% | +12,6% |
| Short se VEX > mediana (60d) | 47 | 11,2 | 68,1% | +3,8% |
| Short se skew 140–180 > tercil 67% (60d) | 40 | 9,5 | 67,5% | +17,9% |
| Short se skew tercil **ou** VEX mediana | 59 | 14,1 | 64,4% | +15,7% |
| Short se skew tercil **e** VEX mediana | 27 | 6,4 | 74,1% | +5,4% |

## 5. Modelo multivariado

Regressão logística com L2 (C=0,1) e 39 features padronizadas, treino expansível
a partir de 60 dias, retreino a cada 15, previsão sempre com dados até D−1.

| Corte de convicção | Ops | Acerto | P&L |
|---|---:|---:|---:|
| 0,00 (opera todo dia) | 88 | 45,5% | −24,7% |
| 0,05 | 73 | 46,6% | −20,0% |
| 0,10 | 61 | 47,5% | −16,7% |
| 0,15 | 49 | 46,9% | −16,5% |

| Referência | Acerto | P&L |
|---|---:|---:|
| Sempre short | 61,4% | +12,1% |

## 6. Modelos não lineares (scikit-learn)

Instalei `scikit-learn` no `.venv` só para este teste. Mesmo protocolo
walk-forward (treino a partir de 60 dias, retreino a cada 15), features
padronizadas quando o modelo exige.

| Modelo | Acerto | P&L | Lado da queda (ops / acerto / P&L) |
|---|---:|---:|---|
| Logística L2 padronizada (C=0,1) | 47,7% | −24,2% | 50 / 58,0% / −6,0% |
| Logística L2 (C=1) | 42,0% | −24,1% | 39 / 53,8% / −6,0% |
| Gradient Boosting, stumps (depth 1) | 54,5% | −23,8% | 52 / 63,5% / −5,8% |
| Gradient Boosting (depth 2) | 59,1% | −16,6% | 52 / **67,3%** / −2,2% |
| Random Forest (depth 3) | 54,5% | −20,6% | 70 / 60,0% / −4,2% |
| **Sempre short** | **61,4%** | **+12,1%** | 88 / 61,4% / +12,1% |

Nenhum modelo não linear bate o sempre-short. O Gradient Boosting chega a
67,3% de acerto no lado da queda — melhor que o skew — mas ainda com P&L
negativo: acerta mais dias e erra nos dias grandes.

## 7. Modelo de magnitude

| Regime | Dias | \|ret seguinte\| médio | 1ª metade | 2ª metade |
|---|---:|---:|---:|---:|
| GEX > 0 | 72 | 0,87% | 0,69% | 1,06% |
| GEX < 0 | 76 | 1,25% | 1,19% | 1,31% |

Único sinal com estabilidade nas duas metades. Prevê **quanto** o mercado anda,
não para onde.

## 8. Modelos divididos por lado

| Modelo | Lado | Ops | Acerto | P&L |
|---|---|---:|---:|---:|
| Logístico | queda | 46 | 56,5% | −6,3% |
| Logístico | alta | 38 | 31,6% | −19,0% |
| Skew 148–188 | queda | 62 | 62,9% | +14,7% |
| Skew 148–188 | alta | 22 | 40,9% | +2,0% |

No logístico, a convicção só funciona do lado da queda: p < 0,35 → 63,0%;
p > 0,65 → 26,3%.

## 9. O que **não** foi testado

- **Redes neurais, SVM e k-NN**; boosting além do Gradient Boosting padrão
  (XGBoost/LightGBM) e tuning de hiperparâmetros por grid search.
- **Modelos de regime explícitos** (Markov switching, HMM, threshold AR).
- **Séries temporais** (ARIMA, GARCH) — a previsão foi sempre de classificação
  binária em uma etapa.
- **Modelos por vencimento**: tudo foi agregado no dia; não foi testado prever
  a direção com o skew de um vencimento específico.
- **Interações e seleção de features**: a logística usou todas as 39, sem
  seleção passo a passo nem termos de interação.
- **Dados que o projeto não tem**: fluxo por corretora, basis futuro/à vista,
  skew 25 delta, intradiário, book de ofertas.
- **Custos de execução**: emolumentos, corretagem e slippage não entraram em
  nenhum P&L.

## 10. Contagem e multiplicidade

| Bloco | Configurações avaliadas |
|---|---:|
| Variantes de skew | 6 |
| Thresholds × definições | 12 |
| Univariados | 55 |
| Regras de regime | 10 |
| Modelo logístico | 1 (4 cortes) |
| Não lineares | 5 |
| Ranges de IV/skew | 11 |
| **Total** | **~100** |

Com ~100 configurações testadas sobre 148 pregões, qualquer resultado isolado
acima de 60% precisa de correção para múltiplos testes — e nenhum sobreviveu.

## 11. O que faria sentido testar a seguir

1. **Modelo de magnitude** (regressão de \|ret\|) com GEX, IV e realized vol —
   onde já existe sinal.
3. **Modelos por vencimento** (frente vs longo) para testar se o skew curto
   carrega mais informação que a média do dia.
4. **Classificação de regime** (calmo vs estressado) antes de qualquer previsão
   de direção — os dados indicam que a direção só tem viés no regime calmo.
