# Por que acerto acima de 50% pode dar P&L negativo

Gerado em 05/12/2026 · janela fora da amostra do `scripts/bova11_model_sides.py`
(84 dias, modelo logístico + modelo de skew 148–188).

## A conta

Acurácia conta **dias**. P&L conta **dinheiro**. São coisas diferentes:

```
P&L esperado por operação = p × ganho_médio − (1 − p) × perda_média
```

onde `p` é a taxa de acerto. O ponto de equilíbrio acontece quando a razão
`R = ganho_médio / perda_média` supera `(1 − p) / p`.

| Acerto | R necessário para empatar |
|---:|---:|
| 40% | 1,50 |
| 50% | 1,00 |
| 56,5% | 0,77 |
| 60% | 0,67 |
| 63% | 0,59 |
| 70% | 0,43 |

Acertar 56,5% só paga se o ganho médio for pelo menos **77% da perda média**.
Se as perdas forem maiores que isso, o resultado é negativo mesmo acertando mais
da metade.

## O caso concreto (LR, lado da queda)

| Métrica | Valor |
|---|---:|
| Operações | 46 |
| Acertos | 56,5% (26 de 46) |
| Ganho médio nos acertos | **+0,79%** |
| Perda média nos erros | **−1,34%** |
| Razão R | **0,59** |
| R necessário para empatar | 0,77 |
| Expectativa por operação | **−0,14%** |
| P&L acumulado | **−6,3%** |

A conta: `0,565 × 0,79 − 0,435 × 1,34 = 0,446 − 0,583 = −0,137%` por operação.
Acerta 26 dias, mas os 20 dias errados custam 70% mais cada um.

## O caso espelho: acerto de 54% com lucro

Modelo de skew 148–188 operando os **dois lados** (144 dias):

| Métrica | Valor |
|---|---:|
| Acertos | **54,2%** |
| Ganho médio | **+1,15%** |
| Perda média | **−0,98%** |
| Razão R | **1,17** |
| R necessário | 0,85 |
| P&L acumulado | **+24,7%** |

Mesma lógica, invertida: acerta pouco mais da metade, mas quando acerta ganha
17% mais do que perde quando erra. O resultado é positivo.

Outro exemplo: o lado da **alta** do skew acerta só **40,9%** e ainda assim tem
P&L **+2,0%**, porque o ganho médio (+1,21%) é 1,77× a perda média (−0,68%).

## Onde o dinheiro se perde

Na carteira do LR-lado-da-queda, os 26 acertos somam **+20,54%** e os 20 erros
somam **−26,81%**. Três dias de alta forte respondem por **−11,15%** — quase
metade do prejuízo:

| Dia | Movimento do BOVA11 | Efeito no short |
|---|---:|---:|
| 25/11 | **+6,39%** | **−6,39%** |
| 21/07 | +2,56% | −2,56% |
| 29/07 | +2,20% | −2,20% |
| **Soma** | | **−11,15%** |

O P&L total foi −6,27%: 26 dias de ganhos pequenos (+0,79% em média) não
pagaram 20 dias de perdas maiores (−1,34% em média), sendo que um único dia
(25/11, o repique de +6,4%) custou mais que o ganho somado de oito acertos.
Short em índice tem essa assimetria estrutural — as quedas são graduais, os
repiques são violentos.

## Por que isso importa para a escolha do modelo

1. **Otimizar acurácia pode piorar o P&L.** Na varredura, exigir VEX alto junto
   com o skew subiu o acerto para 70,4% e derrubou o P&L para +2,1%, porque
   filtrou justamente os dias de movimento grande.
2. **A métrica certa é expectativa por operação**, não acerto. Multiplique por
   número de operações e subtraia custos.
3. **Acurácia serve para comparar modelos com a mesma assimetria.** Comparar
   acurácia entre modelos que ganham/perdem tamanhos diferentes engana.
4. **Cuidado com o "acerto" em séries com viés**: 58% de acerto pode ser só o
   mercado caindo, e 54% pode ser lucrativo se as perdas forem menores.

## Resumo em uma linha

Acerto mede **frequência**; P&L mede **frequência × tamanho**. Um modelo pode
acertar 56% e perder dinheiro se os 44% de erros forem grandes — e pode acertar
41% e ganhar se os acertos forem maiores.
