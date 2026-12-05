# Recorte |skew| ≥ 10 pp — como ficariam os testes

Gerado em 05/12/2026 13:23 · base: skew ATM interpolado (média entre vencimentos) e skew da faixa 148–188 · preço `BOVA11.SA`.

Reproduzir: `.venv/bin/python scripts/bova11_skew_threshold_sweep.py`

## Regra filtrada

Só entra no teste o dia em que **|skew ATM| ≥ 10 pp**; a direção continua vindo do sinal: skew positivo → aposta na queda; negativo → aposta na alta. Entrada no fechamento do dia D, saída no fechamento do pregão seguinte.

## Os 8 dias que passam no filtro

| Dia | Skew ATM | Sinal | Movimento seguinte | Resultado | P&L da operação |
|---|---:|---|---:|---|---:|
| 31/03 | +11.47 | BAIXA | -0.05% | ACERTO | +0.05% |
| 17/06 | -22.12 | ALTA | +0.15% | ACERTO | +0.15% |
| 08/07 | -15.48 | ALTA | +1.34% | ACERTO | +1.34% |
| 06/10 | -10.35 | ALTA | -0.62% | ERRO | -0.62% |
| 07/10 | -23.11 | ALTA | +0.91% | ACERTO | +0.91% |
| 23/10 | +11.62 | BAIXA | -14.51% | ACERTO | +14.51% |
| 04/11 | +13.84 | BAIXA | -1.09% | ACERTO | +1.09% |
| 26/11 | +21.74 | BAIXA | -0.28% | ACERTO | +0.28% |

| Métrica | Valor |
|---|---:|
| Operações | 8 em 7.9 meses (1.0/mês) |
| Acertos | **7/8 = 87.5%** (IC 95%: 52.9–97.8%) |
| Acertos quando apontou queda | 4/4 = 100.0% |
| Acertos quando apontou alta | 3/4 = 75.0% |
| Retorno médio por operação | +2.21% (mediana +0.59%) |
| Retorno acumulado | +17.7% |
| Sem o dia 23/10 | +3.2% em 7 operações |

**Concentração:** o dia 23/10 responde por **+14.5 pp de +17.7 pp** do resultado acumulado (82% do total). Os outros 7 dias somam +3.2 pp.

## Varredura de thresholds

A acurácia sobe conforme o filtro aperta — mas o número de dias despenca. É o formato clássico de recorte escolhido depois de ver o resultado.

### Skew ATM

| Filtro | Dias | Acertos | Acurácia | IC 95% | Queda | Alta | Retorno médio | Retorno total |
|---|---:|---:|---:|---|---:|---:|---:|---:|
| \|skew\| ≥ 0 pp | 146 | 73 | 50.0% | 42.0–58.0% | 46/80 | 27/66 | +0.18% | +25.7% |
| \|skew\| ≥ 3 pp | 36 | 19 | 52.8% | 37.0–68.0% | 13/21 | 6/15 | +0.59% | +21.2% |
| \|skew\| ≥ 5 pp | 20 | 10 | 50.0% | 29.9–70.1% | 6/9 | 4/11 | +0.65% | +13.0% |
| \|skew\| ≥ 7 pp | 13 | 9 | 69.2% | 42.4–87.3% | 6/7 | 3/6 | +1.16% | +15.0% |
| \|skew\| ≥ 10 pp | 8 | 7 | 87.5% | 52.9–97.8% | 4/4 | 3/4 | +2.21% | +17.7% |
| \|skew\| ≥ 15 pp | 4 | 4 | 100.0% | 51.0–100.0% | 1/1 | 3/3 | +0.67% | +2.7% |

### Skew da faixa 148–188

| Filtro | Dias | Acertos | Acurácia | IC 95% | Queda | Alta | Retorno médio | Retorno total |
|---|---:|---:|---:|---|---:|---:|---:|---:|
| \|skew\| ≥ 0 pp | 146 | 73 | 50.0% | 42.0–58.0% | 54/96 | 19/50 | +0.13% | +19.7% |
| \|skew\| ≥ 3 pp | 75 | 41 | 54.7% | 43.4–65.4% | 34/56 | 7/19 | +0.23% | +17.5% |
| \|skew\| ≥ 5 pp | 53 | 30 | 56.6% | 43.3–69.0% | 24/39 | 6/14 | +0.42% | +22.2% |
| \|skew\| ≥ 7 pp | 32 | 21 | 65.6% | 48.3–79.6% | 16/22 | 5/10 | +0.15% | +4.9% |
| \|skew\| ≥ 10 pp | 16 | 10 | 62.5% | 38.6–81.5% | 6/9 | 4/7 | +0.05% | +0.7% |
| \|skew\| ≥ 15 pp | 6 | 5 | 83.3% | 43.6–97.0% | 2/2 | 3/4 | +0.30% | +1.8% |

## O mesmo threshold em outra definição de skew

| Definição | Dias | Acertos | Acurácia | IC 95% | Retorno médio | Retorno total |
|---|---:|---:|---:|---|---:|---:|
| ATM | 8 | 7 | 87.5% | 52.9–97.8% | +2.21% | +17.7% |
| Faixa 148–188 | 16 | 10 | 62.5% | 38.6–81.5% | +0.05% | +0.7% |

Os dois conjuntos se sobrepõem em **6 dias de 8/16** — o rótulo "≥ 10 pp" não identifica os mesmos pregões nas duas definições.

## Teste estatístico do recorte

| Item | Valor |
|---|---:|
| Acurácia observada | 87.5% (7/8) |
| IC 95% (Wilson) | 52.9–97.8% |
| p unilateral vs. 50% | 0.035 |
| p bilateral | 0.070 |
| p ajustado por 12 recortes testados (Bonferroni) | 0.42 |

O p unilateral de 0.035 passaria num teste ingênuo de 5%, mas o filtro foi escolhido **depois** de olhar 12 recortes (6 thresholds × 2 definições), e a correção devolve p≈0.42. Além disso, o IC vai de 53% a 98%: com 8 dias não dá para separar "moeda justa" de "quase infalível".

## Quantos testes seriam necessários

Mantendo a acurácia observada de 87,5%, o IC de 95% encolhe assim:

| Operações | Acertos (87,5%) | IC 95% | Leitura |
|---:|---:|---|---|
| 8 | 7 | 52.9–97.8% | piso acima de 50%, margem apertada |
| 16 | 14 | 64.0–96.5% | piso confortável |
| 20 | 18 | 69.9–97.2% | piso confortável |
| 32 | 28 | 71.9–95.0% | piso confortável |
| 40 | 35 | 73.9–94.5% | piso confortável |

No ritmo de 1.0 operação por mês, chegar a 20 operações leva 20 meses e a 40 leva 39 meses — quase todo o histórico que já existe.

## Como testar isso de forma honesta

1. **Pré-registrar a regra** antes de olhar o resultado: `|skew ATM| ≥ 10 pp`, direção pelo sinal, entrada no fechamento, saída no fechamento seguinte, tamanho fixo.
2. **Rodar para frente**, sem reajustar o threshold: cada dia que passa no filtro vira uma operação registrada (data, skew, direção, P&L).
3. **Medir três coisas**: acurácia de direção, P&L médio por operação e P&L acumulado — porque acertar 7 de 8 com 6 movimentos abaixo de 1,5% não paga o risco de um erro grande.
4. **Fixar o critério de sucesso antes**: por exemplo, IC 95% da acurácia inteiramente acima de 50% depois de 20 operações, e P&L acumulado positivo sem depender de um único dia.
5. **Testar o inverso**: se a regra só funciona porque capturou 23/10 (queda de 14,5%), rodar o mesmo filtro com o sinal invertido e ver quanto do resultado sobrevive — se a diferença for pequena, o filtro não está medindo o que parece.

## Conclusão

- O recorte `|skew ATM| ≥ 10 pp` tem **87,5% de acerto em 8 operações**, mas o retorno é dominado por um único dia de crash e o IC 95% é largo (53–98%).
- Com o mesmo threshold na definição da faixa, a acurácia cai para 62.5% e o retorno médio para +0.05% — sinal de que o 87,5% é frágil, não uma propriedade do modelo.
- O filtro não "conserta" o modelo: ele reduz a amostra até o ponto em que qualquer resultado parece bom. O teste válido é prospectivo e com a regra congelada.
