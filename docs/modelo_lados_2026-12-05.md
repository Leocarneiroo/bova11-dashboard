# Queda vs alta: onde o modelo realmente acerta

Gerado em 05/12/2026 14:39 · janela fora da amostra a partir da sessão 60 (84 dias) · base `history/bova11_features_2026.csv`.

Reproduzir: `.venv/bin/python scripts/bova11_model_sides.py`

## Regra de leitura

Cada previsão é uma operação: se o modelo diz **queda**, vende; se diz **alta**, compra. A acurácia é a fração de vezes que o lado previsto aconteceu; o P&L é o retorno somado das operações daquele lado, close a close, sem custos.

## 1. Modelo combinado (LR) — separado por lado

| Lado previsto | Ops | ops/mês | Acerto | P&L | P&L/op |
|---|---:|---:|---:|---:|---:|
| **queda** | 46 | 11.5 | 56.5% | -6.3% | -0.14% |
| **alta** | 38 | 9.5 | 31.6% | -19.0% | -0.50% |
| *referência: sempre short* | 84 | 21.0 | 61.9% | +12.7% | +0.15% |

O lado da **alta** é o problema: acerta menos que cara-ou-coroa e concentra o prejuízo. O lado da **queda** acerta mais, mas ainda perde para simplesmente vender todo dia.

## 2. Faixas de probabilidade do LR

| Probabilidade de alta | Lado | Ops | Acerto | P&L |
|---|---|---:|---:|---:|
| 0.00–0.35 | queda | 27 | 63.0% | +4.1% |
| 0.35–0.45 | queda | 13 | 53.8% | -3.4% |
| 0.45–0.50 | queda | 6 | 33.3% | -6.9% |
| 0.50–0.55 | alta | 9 | 44.4% | +2.2% |
| 0.55–0.65 | alta | 10 | 30.0% | -1.2% |
| 0.65–1.01 | alta | 19 | 26.3% | -19.9% |

A convicção funciona **só do lado da queda**: abaixo de 0,35 o acerto sobe para ~63%. Do lado da alta, quanto mais convicto o modelo, pior: acima de 0,65 ele acerta ~27%.

## 3. Modelo de skew (faixa 148–188) — separado por lado

| Lado previsto | Ops | ops/mês | Acerto | P&L | P&L/op |
|---|---:|---:|---:|---:|---:|
| **queda** | 62 | 15.5 | 62.9% | +14.7% | +0.24% |
| **alta** | 22 | 5.5 | 40.9% | +2.0% | +0.09% |
| *referência: sempre short* | 84 | 21.0 | 61.9% | +12.7% | +0.15% |

Invertendo o lado da alta (vender quando o skew diz alta): 59.1% de acerto e P&L -2.0%. Ou seja, o lado da alta não é apenas fraco — ele é **levemente invertido**, mas sem retorno suficiente para virar estratégia.

## 4. E se descartarmos o lado da alta?

| Estratégia | Ops | ops/mês | Acerto | P&L |
|---|---:|---:|---:|---:|
| LR completo (os dois lados) | 84 | 21.0 | 45.2% | -25.2% |
| LR só lado da queda | 46 | 11.5 | 56.5% | -6.3% |
| Skew completo (os dois lados) | 84 | 21.0 | 57.1% | +16.7% |
| Skew só lado da queda | 62 | 15.5 | 62.9% | +14.7% |
| Skew queda + VEX acima da mediana (60d) | 27 | 6.8 | 70.4% | +2.1% |
| Regra skew OU VEX (short-only) | 59 | 14.7 | 64.4% | +15.7% |
| Sempre short | 84 | 21.0 | 61.9% | +12.7% |

Descartar a alta sobe a acurácia do skew de 57,1% para 62,9%, mas **reduz o P&L** de +16,7% para +14,7%: o lado da alta acerta pouco (40,9%), porém os acertos são maiores que os erros (+0,09% médio por dia contra −0,24% do lado da queda). Filtrar mais (exigir VEX alto junto) sobe a acurácia para ~70% e derruba o P&L, porque remove justamente os dias de movimento grande.

## 5. Mês a mês do lado da queda (skew)

| Mês | Ops | Acerto | P&L |
|---|---:|---:|---:|
| 2026-06 | 10 | 70.0% | -0.1% |
| 2026-07 | 11 | 63.6% | +0.4% |
| 2026-08 | 8 | 62.5% | -3.1% |
| 2026-09 | 13 | 53.8% | -2.4% |
| 2026-10 | 7 | 85.7% | +21.6% |
| 2026-11 | 13 | 53.8% | -1.7% |

A acurácia fica entre 54% e 70% na maioria dos meses; o P&L é negativo em quatro deles e **positivo quase inteiro em outubro** (+21,6 pp), o mês do crash. Sem esse mês, o lado da queda empata.

## 6. Conclusão

- **Separar melhora a acurácia, não o P&L**: o lado da queda acerta 62,9% contra 57,1% do modelo completo, mas rende +14,7% contra +16,7% — os poucos acertos da alta são grandes.
- **O ganho é do viés, não do modelo**: 62,9% é só 1 pp acima de vender todo dia na mesma janela (61,9%).
- **No modelo combinado a alta é veneno**: 31,6% de acerto e −19,0%, e quanto mais convicto (p>0,65), pior (26,3%).
- **Acurácia e P&L brigam**: exigir VEX junto sobe para 70% e corta o retorno. A melhor combinação segue sendo vender nos dias de regime calmo, ~14 ops/mês, 64% de acerto.
