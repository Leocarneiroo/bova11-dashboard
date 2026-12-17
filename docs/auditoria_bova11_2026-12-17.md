# Auditoria do BOVA11 · 17/12/2026

**Decisão recomendada — corrigir primeiro a base que alimenta os modelos.** O painel e o treinamento chegam a sinais opostos com os mesmos arquivos. A visão diária já permite mostrar concentração, sensibilidade e faixa histórica. A evidência atual não sustenta uma recomendação direcional automática.

[Placar interativo por pregão](placar_auditoria_2026-12-17.html) · [Resultados por data, modelo e amostra](previsoes_reconstruidas_2026-12-17.csv)

Código local `38d9a2b` e site local `5fb6b01`. Último fechamento disponível em 16/12. Revisão por risco, com testes de fórmulas e navegação inicial das 13 páginas. Nenhuma mudança no sistema, nos históricos ou na publicação. As datas abaixo são de 2026, salvo indicação em contrário.

## 1 · O que corrigir antes de confiar nos sinais

| Prioridade | Evidência reproduzida | Correção e teste de aceite |
|---|---|---|
| Crítica · dados de treino | Em 16/12, chamar `build_session` com os cinco CSVs e spot 161,05 produz OI de 432.302.261 e GEX **+31,39 mi**. Após filtrar por família e respeitar a identidade de cada contrato, OI de 205.334.261 e GEX **−31,06 mi**. O site mostra o segundo valor. | [feature_build, linhas 191–226](../scripts/bova11_feature_build.py#L191) percorre todas as famílias, associa volume pelo strike e converte ausências em zero. Reutilizar um único leitor para painel e treino. Validar data, vencimento, ticker, lado e strike, conciliar duplicatas, separar cobertura e preservar nulos. Exigir paridade por vencimento no teste de 16/12. |
| Crítica · vencimentos | Max Pain e Gravidade mostram três dos cinco. Janeiro entra como janeiro de 2026 e sai como vencido. **111.230.474 de OI, 54,17% do total**, estão nos dois vencimentos omitidos. | Trocar o ano do relógio em [Max Pain](../scripts/bova11_max_pain.py#L350) e [Gravidade](../scripts/bova11_gravity.py#L430) pelo inventário usado em [OI Stats](../scripts/bova11_oi_stats_light.py#L323). Esperar 08/01/2027 e 15/01/2027 com 23 e 30 dias até o vencimento. Ordenar por data ISO em todas as abas. |
| Crítica · interpretação | O [4D](../scripts/bova11_diagnostico_4d.py#L386) exibe “Crash Iminente”, “FORTE” e estratégia específica. A direção vem só do [sinal do DEX](../scripts/bova11_diagnostico_4d.py#L1119). Três votos se repetem para alta e baixa. O máximo dos dois placares deu **FORTE em 117 de 117** reconstruções restritas. Vega ficou acima do corte em todas, theta em 116. | Retirar certeza e indicação automática. Exibir os sinais observados, cobertura e frequência histórica por cenário. Validar a força em dados posteriores antes de reativá-la. |
| Alta · unidades | [Trade Score](../scripts/bova11_trade_score_james.py#L252) compara volume financeiro com OI e trata a razão como giro. A razão varia com o prêmio. O casamento D−1 usa só o strike dentro da cadeia. | Usar quantidade negociada por OI quando existir. Até lá, manter volume em R$ separado e comparar apenas contratos idênticos. Uma mudança isolada de prêmio não pode indicar abertura institucional. |
| Alta · concentração | [Insights](../scripts/bova11_insights_auto.py#L852) informa 143% de concentração em 18/12. Divide o módulo da parcela pelo módulo do saldo líquido, reduzido pela compensação entre vencimentos. | Exibir contribuição líquida com sinal e concentração bruta em campos distintos. Para concentração, dividir o módulo de cada GEX de vencimento pela soma dos módulos. Resultado de 18/12 **64,64%**. Somatório deve fechar em 100% quando há exposição. |
| Alta · tempo | [Skew](../scripts/bova11_skew_history.py#L690) abre março de 2025 para dados de 2026. A [chave dia/mês](../scripts/bova11_skew_history.py#L1155) não identifica ano, intervalo de strikes nem versão. Reprocessar outro intervalo pode alterar a série. [Quant](../scripts/bova11_quant_institucional.py#L50) usa o dia de execução e o último preço comum. | Persistir data ISO, momento de coleta, faixa e método. Migrar por cópia auditável. Limitar preços à referência do relatório. Rodar com data antiga e provar que adicionar preços futuros não muda a saída. |
| Alta · fonte de preço | Dez dos 128 registros de spot diferem da série do Quant por pelo menos R$ 0,01. Em 06/05, manual 173,79 e Quant 184,25. Em 24/06, manual 180,00 e Quant 167,61. | Conferir preço bruto, ajuste, horário e origem. Preservar ambos e registrar resolução. Não substituir automaticamente. |
| Alta · qualidade da IV | Em 16/12, BOVAL74, strike 161 de 18/12, tem bid 0,21 e ask 10,83, IV de 94,56%. A put correspondente tem IV de 15,96%. Um único ponto pode dominar o skew. | Registrar spread relativo, idade do preço e origem. Medir IV pareada em strikes comparáveis e testar limites de liquidez. Sem ponto confiável, sinal indisponível. |
| Média · manutenção | A [base de pesquisa](../scripts/bova11_feature_build.py#L343) termina em 04/12, depende de arquivo em /tmp e fixa 2026. A previsão legada termina em 01/10. O [runner](../bova11_runner.py#L1195) admite publicação parcial. | Versionar entradas, regras e resultados. Em falha, identificar a última referência válida de cada aba e impedir mistura de datas no resumo. Distinguir “última coleta” de “pregão anterior”. |

**Outra falha de cálculo** — [RSI de pesquisa](../scripts/bova11_feature_build.py#L77) retorna 50 quando não há perdas, inclusive após 14 altas. Separar série constante de série com ganhos e perdas zero. O teste abaixo não usa RSI.

**Casos de regressão** — o CSV “24 abr W2” de 30/03 contém tickers W4. Já “8 jan W1” de 16/12 tem W1 válido apesar do dia 8. Usar cadastro de séries e sinalizar divergência em vez de impor uma única regra por dia do mês. O [contrato semanal da B3](https://www.b3.com.br/pt_br/produtos-e-servicos/negociacao/renda-variavel/opcoes-semanais-sobre-etfs.htm) identifica a série semanal no ticker. Confirmar também se o OI estava disponível na hora presumida da previsão. Os arquivos sozinhos não provam esse horário.

## 2 · Cálculos conferidos

A suíte local passou nos **111 testes** com `.venv/bin/python -m unittest discover -s tests -p 'test_*.py'`. Uma verificação independente comparou [as gregas compartilhadas](../scripts/bova11_shared.py#L587) com diferenças centrais do preço europeu de Merton em 100 conjuntos de parâmetros, calls e puts, semente 42. Erro absoluto máximo de 3,8×10⁻¹⁰ em delta, 7,8×10⁻⁸ em gamma, 1,4×10⁻⁶ em vanna, 2,0×10⁻⁵ em charm anual e 1,0×10⁻¹⁰ em theta diário. Isso valida essas fórmulas nos casos testados. Não valida a origem das IVs nem comportamento de participantes.

Recalculei os totais a partir das linhas lidas pelo parser comum, com agregação independente. Em 16/12, 354 linhas de strikes nos cinco fechamentos viraram 190 pares válidos, ou 380 opções. Para GEX usei 0,01 × spot² × soma de (gamma call × OI call − gamma put × OI put), multiplicador 1 do projeto. É uma hipótese de sinais. DEX usa spot × soma de delta assinado × OI. Max Pain minimiza a soma dos valores intrínsecos ponderados pelo OI em cada vencimento.

| Vencimento | OI | GEX em R$ mi por 1% | Max Pain |
|---|---:|---:|---:|
| 18/12 | 86.073.000 | −44,42 | 170 |
| 23/12 | 5.591.425 | −5,47 | 165 |
| 30/12 | 2.439.362 | +1,97 | 165 |
| 08/01/2027 | 54.488.474 | +1,24 | 165 |
| 15/01/2027 | 56.742.000 | +15,61 | 169 |

O saldo bate com Rankings, Insights, Market Gamma e 4D nos campos correspondentes. Conferi os três mínimos visíveis de dezembro e calculei os dois de janeiro. O nível de menor desembolso no vencimento não determina onde o ETF vai fechar amanhã.

**Unidades pendentes.** O [4D](../scripts/bova11_diagnostico_4d.py#L275) usa vega × OI para VEX e DEX em reais. [Perfis](../scripts/bova11_tex_dex_vex.py#L368) usa vanna × OI para VEX e delta em cotas. Separar “Vega”, “Vanna”, “Delta em cotas” e “Delta financeiro”. A soma bruta de vega é 1,847 bilhão. Se o fornecedor usa volatilidade em unidade decimal, +1 ponto percentual equivale a 0,01 e a exposição seria 18,47 milhões. Confirmar a escala no fornecedor antes de rotular ou alterar os cortes. Ver [definição de vega da OIC](https://www.optionseducation.org/advancedconcepts/vega). O TEX bruto de −25,46 milhões reproduz o painel, sujeito à base diária do arquivo.

**Flip.** A busca compartilhada exige troca de sinal na curva por spot e respeita lacunas. Com IV observada em 78,0% do OI, manter flip indisponível. Em Perfis, interpolar cobre mais 3,2 pontos e ainda deixa 18,8% de fora. O GEX parcial modelado de +103,15 milhões e o estático de −31,06 milhões têm coberturas e métodos diferentes. Não usar um para preencher o outro.

## 3 · Como ficaria a leitura de 16/12 e do pregão seguinte

**Fechamento de 16/12 — R$ 161,05, +0,47%.** No dia 15 eram R$ 160,30. O GEX estático passou de −67,73 para −31,06 milhões. O DEX passou de −4,50 para −4,09 bilhões. O PCR de OI caiu de 1,035 para 0,988. O OI observado passou de 205,14 para 205,33 milhões. Essa diferença entre fotografias inclui entrada e saída de séries. Para medir mudança de posição, separar contratos comuns, novos e ausentes. O volume financeiro de puts no painel foi R$ 119,5 milhões contra R$ 57,2 milhões de calls. Esses dados não identificam quem comprou, vendeu ou fez hedge.

**Próximo pregão a partir dessa base — 17/12, sem indicação direcional validada.** A geração local ocorreu às 13h26 de 17/12. Esta é uma reconstrução retrospectiva e nunca deve contar como previsão publicada antes da abertura. Não há fechamento de 17/12 no conjunto analisado para projetar 18/12.

- **Faixa de referência para o fechamento** de R$ 158,67 a R$ 163,43. Usa o percentil 80 dos retornos absolutos históricos elegíveis, ±1,48% sobre R$ 161,05. Mediana de movimento de 0,73%, cerca de R$ 1,18. Não representa mínima, máxima, alvo, stop ou garantia de cobertura.
- **Dentro da faixa**, registrar se houve alta ou queda e a distância até o centro. **Abaixo de R$ 158,67**, registrar surpresa negativa e revisar a exposição em 158 e 157. **Acima de R$ 163,43**, registrar surpresa positiva e reavaliar a cadeia até 165. Os extremos estáticos de GEX são 157 (−18,48 mi) e 169 (+13,84 mi). Não assumir suporte, resistência ou toque intradiário.
- **O que acompanhar** — concentração de 18/12, possível migração para janeiro, liquidez dos strikes próximos de 161 e cobertura de IV. Se faltarem vencimentos ou o preço estiver defasado, suspender o cenário automático e explicar o motivo.
- **Sinal experimental** — na amostra restrita, os três modelos inclinam para queda. Na ampla, XGBoost muda para alta. A discordância, a baixa discriminação das altas e o resultado contra a referência justificam a abstenção.

## 4 · Teste preditivo e placar

**Pergunta.** Com o fechamento de D conhecido, o fechamento no próximo pregão da B3 supera o de D? Fechamento a fechamento serve para testar direção. Rentabilidade exigiria preços executáveis depois da emissão, custos, spread e regras de execução.

**Dados.** Entre 03/03 e 16/12, 199 fechamentos da série local do Quant, em centavos, coincidiram nas datas com o [calendário de negociação da B3](https://www.b3.com.br/pt_br/noticias/calendario-de-negociacao-da-b3-confira-o-funcionamento-da-bolsa-em-2026.htm). Usei essa fonte única para o teste, sem substituir spots manuais. Os 148 retornos rotulados do arquivo anterior concordam com a série dentro de 0,01 ponto percentual. A próxima data vem do calendário mesmo sem cadeia no dia seguinte. Assim, 09/12 é avaliado contra 10/12. Nunca contra 15/12.

**Seleção.** Identifiquei 158 datas pelos nomes de fechamento e 154 com pernas aproveitáveis. Filtrei vencimentos posteriores à data, conferi as famílias dos dois tickers e descartei sessões com duplicidade, fechamento ativo vazio, OI desconhecido ou grega essencial ausente em posição aberta. Restaram 144 datas na amostra ampla. Das 139 comparáveis com o cache, 101 mudaram de OI e oito inverteram o sinal do gamma. Em 28/10, o OI caiu de 2,568 bilhões para 625,0 milhões.

Para testar sensibilidade à coleta, exigi também pelo menos cinco vencimentos e retirei dias com vencimento ativo identificado somente pelo Volume. Os casos detectados foram 20/05, 25/08, 08/10, 09/10 e 26/10. Restaram **117 datas restritas**, 112 comparáveis ao cache, 76 diferenças de OI e sete inversões de GEX. Cinco vencimentos são um filtro de pesquisa, sem garantia de completude. A regra pode excluir datas válidas. As amostras se sobrepõem e não devem ser somadas.

**Protocolo.** Regressão logística padronizada com C=0,1, Random Forest com 120 árvores, profundidade 3 e mínimo de 8 por folha, XGBoost com 60 árvores, profundidade 2 e taxa 0,04. Semente 42 nas árvores. Variáveis em D — PCR de OI, GEX e DEX divididos por spot × OI, vega e theta por OI, retorno diário e desvio amostral dos cinco últimos retornos. Sem IV interpolada, sem RSI e sem variáveis do pregão alvo. Corte de alta acima de 0,5. A direção 4D foi reconstruída pelo sinal do DEX. Não há arquivo de previsões ao vivo que comprove quais alertas foram vistos pelo usuário.

Após a janela inicial de volatilidade, 113 datas restritas tinham entradas utilizáveis. Treino expansivo a partir de 60 resultados conhecidos, refeito a cada previsão usando só alvos já encerrados até D. Sobram 52 avaliações e uma linha sem desfecho. Avaliação restrita de 06/08 a 15/12, com resultados até 16/12. As mesmas regras geraram 78 avaliações na ampla desde 22/06. A frequência histórica de altas no treino ficou abaixo de 50% em todas as previsões. Por isso a referência indicou queda sempre. A Brier mede erro quadrático da probabilidade de alta, quanto menor melhor.

| Método | Restrita | Alta prevista correta / emitida | Queda prevista correta / emitida | Brier restrita | Ampla |
|---|---:|---:|---:|---:|---:|
| Frequência histórica | 31/52 · 59,6% | — | 31/52 | 0,244 | 45/78 · 57,7% |
| Random Forest | 30/52 · 57,7% | 0/1 | 30/51 | 0,259 | 36/78 · 46,2% |
| 4D pelo DEX | 29/52 · 55,8% | 12/26 | 17/26 | — | 36/78 · 46,2% |
| XGBoost | 28/52 · 53,8% | 1/5 | 27/47 | 0,271 | 36/78 · 46,2% |
| Logística | 27/52 · 51,9% | 1/6 | 26/46 | 0,263 | 36/78 · 46,2% |

**Onde falha.** Houve 21 altas reais. Random Forest não acertou nenhuma e XGBoost acertou uma. A diferença entre o primeiro e o segundo é de apenas um pregão. O histórico curto, a seleção por cobertura, a ausência de horário de disponibilidade e a exploração anterior dos mesmos meses impedem declarar um vencedor. Estes resultados não são um teste prospectivo independente.

| Origem → alvo | Retorno | Leitura da amostra restrita |
|---|---:|---|
| 25/11 → 26/11 | +6,39% | Todos erraram a direção. A faixa também falhou. |
| 30/11 → 01/12 | −2,33% | O 4D errou. Os três modelos e a referência acertaram a direção e subestimaram o tamanho pela faixa comum. |
| 08/12 → 09/12 | +0,47% | Só XGBoost acertou. |
| 09/12 → 10/12 | −1,77% | Todos acertaram a direção. O fechamento saiu da faixa. |
| 15/12 → 16/12 | +0,47% | Todos erraram a direção. O fechamento ficou na faixa. |

**O alerta de queda extrema.** O cenário 5 do 4D apareceu 22 vezes nos 52 testes. Houve 15 quedas, sete altas e nenhuma queda de 2% ou mais. O pior retorno foi −1,83%. A única queda de pelo menos 2% veio fora do alerta. O corte de 2% é ilustrativo. Na amostra ampla, houve 15 quedas em 26 alertas, mesma taxa da referência geral. Não há base para chamar isso de “crash iminente”.

**Magnitude.** O estudo anterior sugeria movimentos maiores quando GEX era negativo. A conclusão é sensível aos filtros. Em 23/10, a queda subsequente de 14,51% coincide com 82 pernas sem OI na data-base e sai da amostra. Em 116 pares restritos, o movimento absoluto médio foi 0,95% com GEX negativo e 1,01% com positivo. No teste cronológico, condicionar a mediana ao sinal do GEX deu erro absoluto médio de 0,618 ponto percentual, contra 0,613 na mediana simples. O intervalo simples de percentil 80 cobriu **42/52** e **63/78** fechamentos, respectivamente, nas duas amostras. Verificar também a largura para não premiar faixas excessivas.

**Como ler o CSV.** Filtrar uma amostra por vez. Cada linha é uma simulação. Retorno em %, campos p_alta em escala 0–1 sem calibração garantida, mag e q80 em fração, hit e dentro_faixa com 1 para acerto e 0 para erro. As duas linhas de 16/12 são reconstruções pendentes, uma por amostra, sem acerto calculado. A faixa usa o quantil sem condicionamento. Datas e valores reconstruídos podem diferir do que estaria disponível no momento original.

## 5 · Frontend e celular

Inspecionei o índice e as 13 páginas locais no Chrome em 360, 390, 768 e 1440 px de largura, com 800 px de altura. São medidas da tela inicial de cada página aberta individualmente e do índice com iframe. Não cobrem todos os filtros, dispositivos físicos, leitores de tela ou desempenho em rede móvel.

**Problemas de uso.** Em 360 px, o índice repete o título três vezes, horário e tema duas vezes. O iframe começa perto de 410 px e os números principais ficam abaixo da primeira tela. A data de geração em 17/12 ganha mais destaque que a referência de 16/12. Skew exige 708 px e 4D exige 692 px mesmo em 390 px. O 4D chega a 1.476 px em tela de 1.440. OI Stats exige 18.937 px verticais, Gravidade 13.558 e Perfis 12.055 em 360 px. Listar tudo ao mesmo tempo impede comparação rápida.

**Proposta de navegação.** Seis destinos, mantendo acesso aos detalhes existentes. No celular, barra inferior com Hoje, Próximo, Posições, Placar e Mais. Mais abre Exposições e Volatilidade. No desktop, os seis ficam visíveis. Um cabeçalho único com ativo, data-base, spot, variação, cobertura e tema. Os filtros de data e vencimento acompanham a troca de aba. Mostrar um dado, a mudança e a explicação antes do detalhe.

| Aba atual | Destino | Primeira ação útil |
|---|---|---|
| Rankings & Overview | Hoje | Ver os três movimentos que mais alteraram OI, volume e IV. Abrir decomposição por ativo. |
| Insights Analíticos | Hoje | Unir ao resumo acima. Cada conclusão abre os dados e a cobertura que a sustentam. |
| Trade Score & Bias | Posições | Ordenar por liquidez, variação e qualidade do preço. Mostrar a fórmula e rotular pontuação heurística. |
| OI Stats | Posições | Ver distribuição de um vencimento por vez, com comparador opcional e concentração em três strikes. |
| Chain OI Changes | Posições | Fixar ticker e strike. Mostrar OI, mudança e volume com demais colunas no detalhe. Preservar exportação. |
| GEX & MaxPain | Exposições | Abrir saldo estático, extremos e participação bruta por vencimento. |
| Market Gamma | Exposições | Incorporar à visão de GEX. Alternar distribuição por strike e simulação por spot. Explicar o flip ausente. |
| GEX DEX VEX TEX CEX | Exposições | Uma grega por vez, unidade explícita, observado e estimado separados. Carregar o restante sob demanda. |
| Max Pain Relevance | Posições | Unir com Gravidade. Mostrar preço de menor desembolso, distância e prazo. Pontuação em pontos, sem aparência de probabilidade. |
| Mapa Gravitacional | Posições | Sobrepor centros de massa na mesma escala de strikes. Explicar ponderação ao tocar. |
| Skew & IV History | Volatilidade | Gráfico primeiro, calendário recolhido, atalhos de 5, 20 e 60 pregões. Resolver o conflito entre “156 selecionadas” e “0 de 156”. |
| Quant Institucional | Volatilidade | Confrontar IV com volatilidade realizada e tendência. Informar fonte e último pregão comum. Trocar a dependência de scroll para zoom por botões. |
| Diagnóstico 4D | Próximo pregão | Manter matriz como detalhe de pesquisa. Exibir cenário condicional, frequência de ocorrência, falhas e condição para abstenção. |
| Nova visão | Placar | Abrir último resultado com sinal original, fechamento realizado, erro, faixa e histórico filtrável. |

**Aceite mobile.** Sem rolagem lateral da página a partir de 320 px, preservando rolagem interna em tabelas. Usar colunas flexíveis com mínimo zero e gráficos contidos no pai. Uma área principal de rolagem. Controles com meta de 44 px, rótulos legíveis, foco de teclado e ícones com nomes acessíveis. Datas e valores em pt-BR, com sinal e texto além de cor. Verificar claro e escuro nos gráficos. No teste atual os sete controles medidos de Skew ficaram abaixo de 36 px. Fixar versão do Chart.js e prever resumo textual se a biblioteca externa falhar.

## 6 · Próximas hipóteses e aprendizagem

| Pergunta | Dados e variável | Como validar |
|---|---|---|
| Onde o risco está migrando? | Variação de OI de contratos comuns, participação por prazo e concentração por strike. Separar séries novas e vencidas. | Ver se a mudança persiste após o vencimento. Tratar rolagem como hipótese. |
| A dispersão aumentará amanhã? | Mediana e quantis de retorno absoluto, IV ATM de prazo constante, volatilidade realizada de 5 e 20 dias, distância ao vencimento e concentração. | Comparar erro absoluto, perda por quantil, cobertura e largura com o histórico simples. |
| A superfície está assimétrica? | Diferença de IV entre put e call de 25 delta, curvatura e inclinação entre prazos. Interpolar somente com vizinhos líquidos, mesmo vencimento e unidades verificadas. | Testar contribuição incremental sobre preço e volatilidade, retirando um grupo por vez. |
| Existe efeito de aproximação de um strike? | Distância normalizada até Max Pain ou maior OI por vencimento, em unidades de volatilidade. | Medir redução de distância até o vencimento contra o strike próximo e dias comparáveis. Não contar toque sem máxima e mínima. |
| A direção melhora em algum regime? | PCR, delta normalizado, momentum, spreads e variação do OI, com poucas variáveis previamente escolhidas. | Medir sensibilidade em altas e quedas, acurácia balanceada, Brier, calibração e fração de dias com sinal. Comparar com frequência histórica e preço sozinho. |

**Dados adicionais prioritários.** Série diária versionada de abertura, máxima, mínima, fechamento e ajustes do ETF. Calendário, cadastro de instrumentos, horário de captura, unidade das gregas e quantidade negociada. Para execução intradiária, acrescentar negócios e cotações com horário e custos. Os CSVs atuais não identificam posição líquida dos dealers, agressor, corretora, ordem de toque ou P&L realizável.

**Ciclo diário proposto**

1. Validar a coleta e congelar os arquivos de D com hash, fonte, horário de disponibilidade, cobertura e versão. Bloquear totais incompletos. Comparar preços antes de aceitar o fechamento.
2. Emitir um registro por modelo, origem e pregão-alvo antes do horário de corte. Guardar data e hora em São Paulo, versão, janela, entradas, probabilidade, direção ou abstenção, faixa, justificativas e referência. Separar simulação e emissão real. Emissão atrasada fica fora do placar prospectivo.
3. Após o fechamento alvo, anexar a realização sem editar a emissão original. Se faltar dado, manter pendência. Marcar empate separadamente e conservar abstenções no denominador da cobertura.
4. Mostrar último erro e janelas de 20, 60 e todos os pregões, com tamanho amostral. Abrir por lado, mês, vencimento e qualidade. Distinguir erro de dados, direção errada, faixa estreita e dia sem previsão. Registrar hipóteses de causa sem inferir causalidade de um caso.
5. Atualizar métricas diariamente. Treinar candidato em paralelo com resultados já conhecidos. Reservar o próximo bloco cronológico sem usá-lo para escolher hiperparâmetros ou limiares. Comparar nos mesmos dias, registrar mudanças e manter reversão de versão. Promover só quando o ganho se repetir em blocos futuros, com calibração e cobertura preservadas. Evitar reajustar pesos após cada erro.
6. Para qualquer simulação econômica, definir entrada executável, saída, spread, emolumentos, slippage e risco de cauda. Medir resultado líquido e perda máxima separadamente do acerto.

**Ordem de entrega recomendada.** Primeiro unificar ingestão, datas e unidades e refazer o histórico em cópia. Depois validar paridade entre abas e corrigir a navegação mobile. Em seguida lançar Próximo pregão e Placar em observação, começando pela faixa histórica. A decisão de liberar um modelo direcional depende de evidência futura. A taxa de acerto pode piorar com mudanças de regime.
