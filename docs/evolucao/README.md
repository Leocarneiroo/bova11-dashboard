# Evolução do BOVA11

Origem em [auditoria de 17/12/2026](../auditoria_bova11_2026-12-17.md). Os artefatos da auditoria representam a versão anterior. O placar reconstruído não é um histórico de previsões emitidas.

| Frente | Entrega e critério de revisão |
|---|---|
| [01](01.md) · Dados de treino | Conciliar família, identidade, duplicatas, volume, OI incompleto e RSI. Reproduzir OI 205.334.261 e GEX −31,06 mi em 16/12. Versionar a base sem sobrescrever o cache. |
| [02](02.md) · Calendário de vencimentos | Max Pain e Gravidade com os cinco vencimentos em ordem, janeiro com 23 e 30 DTE. Conferir pontuações, prazos e concentração. |
| [03](03.md) · Diagnóstico | Separar cenário de previsão, retirar certeza e sugestões automáticas, identificar unidades e cobertura. |
| [04](04.md) · Contratos | Trade Score e Chain com comparação de contratos idênticos, liquidez e unidades consistentes. |
| [05](05.md) · Resumo | Rankings e Insights conciliados, participação bruta de 64,64% para 18/12 e contribuição líquida identificada. |
| [06](06.md) · Superfície | Histórico por data ISO, faixa e método. IV pareada com controle de qualidade, calendário e filtros móveis. |
| [07](07.md) · Preços | Quant limitado a D, divergências entre fontes rastreáveis, preços e datas disponíveis para análise histórica sem dados futuros. |
| [08](08.md) · Exposições | Unidades de delta, vanna, vega, theta, charm, origem e cobertura explícitas. Separar perfis modelados e estáticos. |
| [09](09.md) · Previsões | Calendário de pregões, emissão com horário de corte e versão, abstenção e liquidação por data exata, histórico imutável. |
| [10](10.md) · Próximo pregão e placar | Leitura diária, cenários e faixa de fechamento. Separar reconstruções e emissões, erros por lado, data e regime. |
| [11](11.md) · Modelos | Validação temporal, referência simples, candidatos, direção, magnitude, calibração e monitoramento sem promoção automática. |
| [12](12.md) · Navegação | Hoje, Próximo pregão, Posições, Exposições, Volatilidade e Placar. Acesso a todos os detalhes, tema único, uso móvel. |
| [13](13.md) · Integração | Runner com data e cobertura coerentes, proteção contra mistura de datas, execução em cópia, documentação operacional e testes integrados. |

As fontes externas que faltarem devem ser explicitadas. Não inventar quantidade negociada, horário de captura, participantes, preços de execução ou unidades não confirmadas. Preservar os dados e históricos originais.

## Revisão integrada de 17/12/2026

Execução em cópia isolada com os CSVs de 15 e 16/12, spots de R$ 160,30 e R$ 161,05 e strikes de 142 a 181. O índice e os 15 relatórios passaram pelo validador. Em 16/12, cinco vencimentos somaram 205.334.261 de OI e GEX de −31.060.139,36. O filtro de liquidez do estudo reteve 7,32% do OI para IV. A cobertura bruta e a do Skew usam critérios diferentes.

O Chrome sem interface carregou o índice e os 15 relatórios em 320, 360, 390, 768 e 1440 px. Sem erro de JavaScript nem rolagem horizontal da página após corrigir o conflito de formatação do Trade Score. Tabelas largas têm rolagem interna. Verificados a busca por contrato, a persistência do tema escuro e o filtro por modelo no Placar. Faltam aparelho físico e leitor de tela.

### Reconstrução temporal até 16/12/2026

Das 115 linhas elegíveis, 60 serviram para o treino inicial, 54 tinham resultado após o treino e uma aguardava o fechamento seguinte. As datas-base avaliadas vão de 05/08 a 15/12, com lacunas. A cada passo o treino incorpora apenas resultados já disponíveis. O Placar exclui o aquecimento, prioriza emissões preservadas sobre simulações equivalentes e oculta desfechos posteriores à data-base consultada.

| Modelo | Acertos | Alta | Queda | Brier (menor é melhor) |
|---|---:|---:|---:|---:|
| Frequência histórica | 33/54 | sem sinal | 33/54 | 0,2405 |
| Regressão logística | 28/54 | 1/7 | 27/47 | 0,2534 |
| Random Forest | 32/54 | 0/1 | 32/53 | 0,2516 |
| XGBoost | 32/54 | 2/5 | 30/49 | 0,2575 |

A referência sinalizou queda em todas as datas. A concentração em um lado e a amostra pequena limitam a interpretação. Nenhum candidato superou a referência em acerto ou Brier. A faixa comum, calculada pelo percentil 80 dos retornos absolutos anteriores, incluiu 42 de 54 fechamentos (77,8%). Não mede máximas e mínimas intradiárias.

A emissão de teste para 17/12 ocorreu após a abertura e foi classificada como atrasada. O sistema manteve abstenção direcional e mostrou faixa de R$ 158,76 a R$ 163,34. A repetição da execução preservou cinco registros únicos. O modelo de produção continua sem promoção automática. Os resultados acima são reconstruções e podem variar com revisões dos preços ou datas de modificação dos CSVs sem ano explícito.
