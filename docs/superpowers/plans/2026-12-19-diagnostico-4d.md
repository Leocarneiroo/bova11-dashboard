# Plano de implementação do Diagnóstico 4D e das exposições do BOVA11

> Para execução por agentes, usar superpowers:executing-plans em ordem, com revisão por entrega. A alternativa superpowers:subagent-driven-development exige delegação autorizada. Marcar cada caixa após verificar o resultado.

**Objetivo** — Explicar o nível, a mudança e a robustez das exposições por série, strike, vencimento e carteira, usando os mesmos dados nas 13 abas.

**Arquitetura** — Normalizar os registros uma vez por sessão lógica. Funções Python puras recebem os mesmos registros e premissas tanto no runner quanto nos módulos isolados. As páginas consomem resultados identificados por versão, sem recalcular fórmulas em JavaScript. Manter os geradores HTML atuais.

**Tecnologias** — Python, unittest, NumPy, pandas e HTML/JS existentes. Nenhum serviço novo para o núcleo.

**Base** — `feature/diagnostico-3d-exposicoes`, revisão `fde3095`, 19/12/2026. Caminhos relativos à raiz. Os nomes iniciados por bova11_ nas tabelas de módulos ficam em `scripts/`, salvo `bova11_runner.py` na raiz.

---

## Ordem e regras de entrega

| Entrega | Depende de | Resultado verificável |
|---|---|---|
| P0 · 01–04 | Base atual | Fotografia observada auditável, fotografia estimada separada, unidades consistentes |
| P1 · 05–08 | P0 | Explicação diária, vencimentos, robustez e simulação de hedge |
| P2 · 09–10 | 01–03 | Migrações, liquidez, estrutura a termo e histórico |
| P3 · 11–12 | P1 e P2 | Distribuição implícita e modelos avaliados fora da amostra |
| Integração · 13 | A cada entrega | Páginas validadas localmente e compatibilidade histórica |

Cada tarefa é uma unidade de revisão. Executar primeiro o teste descrito, verificar a falha esperada, implementar, repetir o teste e registrar o diff com seus testes em um commit isolado. Para cada arquivo de teste indicado, executar a partir da raiz, substituindo o nome conforme a tarefa. Exemplo da primeira entrega:

```bash
python3 -m unittest discover -s tests -p 'test_contracts_audit.py' -v
git diff --check
```

Preservar `history/`, CSVs originais e `output/`. Usar diretórios temporários para geração e cópias de históricos. Publicação e alteração dos sinais operacionais ficam fora desta execução.

## P0 — Dados e motor comum

### 01 · Recuperar contratos sem gregas

Arquivos existentes — `bova11_ingest.py`, `bova11_shared.py`, `bova11_expiry_family.py`, `tests/test_contracts_audit.py`, `tests/test_bova11_xlsx.py`.

- [ ] Fixar duas amostras locais de regressão. Em 16/12/2026, spot 161,05, cinco vencimentos com gregas. Em 17/12/2026, spot 162,69, dois mensais com gregas e três semanais em layout de volume. Nos semanais esperar 41, 40 e 30 strikes, 186 lados com OI positivo, soma de OI 64.594.946 e apenas 12 lados com OI positivo e 0 < bid ≤ ask, antes do filtro de spread.
- [ ] Em `ingest_session`, detectar cabeçalho e largura 11/21/23 independentemente do nome. Reaproveitar `read_volume_records` também quando o arquivo principal for de volume. Normalizar os dois lados, ler strike no índice 5 do layout 11 e preservar volume, OI e ofertas separadamente. Avisar quando faltar o arquivo de gregas.
- [ ] Filtrar família e ano real, inclusive dezembro/janeiro. Conciliar por sessão, vencimento, ticker, lado e strike com `reconcile_records`. Repetição idêntica conta uma vez. Conflito não resolvido fica sinalizado e indisponível. Nunca unir vencimentos pelo strike isolado.
- [ ] Verificar arquivo vazio, vencimento ativo ausente versus D−1, ticker inválido, OI zero, OI desconhecido, cotação XLSX antiga e ausência de XLSX. OI ausente não vira volume nem posição de ontem. Com OI desconhecido mostrar cobertura por contagem e OI conhecido, sem percentual global enganoso.

### 02 · Unificar convenções sem quebrar históricos

Criar `scripts/bova11_exposures.py` e `tests/test_exposure_units.py`. Adaptar `bova11_shared.py`, `bova11_tex_dex_vex.py`, `bova11_feature_build.py`, `bova11_diagnostico_4d.py` e `bova11_greek_secondary.py`.

- [ ] Inventariar `EXPOSURE_SPECS`, `calc_*_components`, limiares e consumidores. Atualmente VEX significa Vega no 4D e Vanna nos perfis. Preservar a coluna histórica legada com metadados de versão e nome explícito. Criar chaves distintas `vanna_per_pp` e `vega_brl_per_pp`. Não transferir o corte de Vega para Vanna. Manter as 16 combinações antigas identificadas como legado até recalibração.
- [ ] Definir registro por lado com data, vencimento, ticker, strike, OI, ofertas, IV decimal, gregas, fonte por campo, horário quando disponível e ressalvas. Resultado por métrica inclui valor, unidade, cenário, versão, contribuição parcial, cobertura por OI e contagem de ausências. Separar valor informado, recalculado e imputado. A visão combinada escolhe uma única origem por campo.
- [ ] Validar unidade do OI, fator de cotação, multiplicador, escala de Vega, base diária do Theta e estilo de exercício por série contra especificações e amostras do fornecedor. Se inconclusivo, manter a unidade original identificada e impedir soma incompatível. Usar `resolve_pricing_context` para taxa, forward por paridade e carregamento. Registrar fonte e data, sinalizar taxa fixa ou fallback. Centralizar calendário, feriados, D0 e conversão coerente entre ano civil e útil.
- [ ] Para inventário assinado, usar quantidade equivalente Q = OI × multiplicador validado × peso. Para gregas de uma opção comprada e IV decimal, adotar o contrato abaixo. DEX financeiro é equivalente direcional, não P&L.

| Campo | Cálculo por lado |
|---|---|
| GEX em R$ por 1% | Q × Gamma × S² × 0,01 |
| DEX em cotas e R$ | Q × Delta e Q × Delta × S |
| Vanna em cotas por 1 p.p. | Q × ∂Delta/∂IV × 0,01 |
| Vega em R$ por 1 p.p. | Q × ∂Preço/∂IV × 0,01 |
| TEX em R$ por dia | Q × Theta diário |
| CEX em cotas por dia | Q × mudança diária de Delta pelo tempo |

- [ ] Testar S=100, Q=10, Gamma=0,02, Delta=0,5, Vega por unidade=20. Esperar GEX=20, DEX=5 cotas ou R$ 500 e Vega=R$ 2/p.p. Inverter Q inverte todos os sinais. Não inverter novamente a put cujo Delta já é negativo.

### 03 · Reconstruir IV e gregas

Criar `scripts/bova11_iv_surface.py`, `tests/test_iv_surface.py`. Reutilizar `bova11_tex_dex_vex.py`, `bova11_shared.py`, `bova11_xlsx.py` e `tests/test_bova11_estimated_profiles.py`.

- [ ] Preservar gregas válidas, inclusive zero. Com IV confiável recalcular faltantes por Black-Scholes-Merton para europeias. Reutilizar `_bs_vega`, Delta, Gamma, Theta, Vanna e Charm existentes. Para americanas usar árvore binomial com exercício antecipado e testar convergência. Estilo desconhecido só admite cenário explicitamente aproximado.
- [ ] Hierarquia de IV por contrato: CSV válido, XLSX da sessão, inversão do preço por bisseção com limites de arbitragem e spread aceitável, interpolação interna por lado e vencimento, variância total entre prazos no mesmo log(K/F), superfície anterior ajustada pela variação ATM comparável. Registrar método e idade. Sem âncora confiável manter ausente. Nunca extrapolar silenciosamente.
- [ ] Preservar limite atual de R$ 5 entre strikes na interpolação local. Rejeitar ofertas cruzadas, preço fora de limites e variância temporal decrescente. Estressar apenas os campos estimados com IV relativa ±20%, distinguindo esse choque de pontos percentuais.
- [ ] Testar recuperação da IV de preço sintético de 20% com erro absoluto < 0,0001 em opção líquida ATM. Comparar gregas com diferenças finitas. Testar prazo zero, asa sem vizinhos, vencimento inteiro mascarado e ausência de D−1. IV imputada nunca entra como observada no IV Rank.

### 04 · Cenários de inventário e incerteza

Criar `scripts/bova11_inventory.py`, `tests/test_inventory.py`. Integrar em `bova11_exposures.py` e `bova11_diagnostico_4d.py`.

- [ ] Manter referência histórica com convenções próprias por indicador. Adicionar carteira coerente com pesos +1/−1 para calls/puts, inversão, ambos vendidos e reduções relativas de 20% em cada lado. Aplicar o mesmo inventário a todas as gregas dessa carteira.
- [ ] Criar cenário exploratório de fluxo com ΔOI, volume, variação de IV, prêmio ajustado pelo Delta e distância ao forward. Normalizar com dados anteriores, documentar sinais e coeficientes, limitar pesos a [−1,1]. Sem evidência, mostrar cenário indisponível. OI e volume não identificam o participante.
- [ ] Simular 2.000 carteiras com semente registrada, choques comuns por vencimento e lado, distinguindo incerteza de IV e de pesos. Inicialmente usar distribuição uniforme em faixas de estresse documentadas, sem atribuir probabilidade empírica ao inventário. Verificar estabilidade com o dobro de simulações.
- [ ] Exibir P10/P25/P50/P75/P90, frequência de cada sinal, sem raiz e múltiplas raízes. Percentis de flip condicionados a existir raiz na faixa. Testar determinismo, pesos nulos e inversão global que conserva raízes e troca o sinal. Sem amostra observável de dealers, validar utilidade do cenário, nunca acurácia do inventário.

## P1 — Mudança e robustez

### 05 · Compensação e impacto de vencimentos

Criar `scripts/bova11_exposure_scenarios.py` e `tests/test_exposure_scenarios.py`. Integrar `bova11_market_gamma.py`, `bova11_auto.py` e `bova11_diagnostico_4d.py`.

- [ ] Calcular bruto pela soma dos módulos **antes** de agregar por strike. Regressão mínima para contribuições em reais:

```python
from math import fsum

def compensation(legs):
    if not legs or any(x is None for x in legs):
        return None
    gross = fsum(map(abs, legs))
    return 1 - abs(fsum(legs)) / gross if gross else None

assert compensation([10, -10]) == 1
assert compensation([10, 10]) == 0
assert compensation([0]) is None
assert compensation([10, None]) is None
```

- [ ] Retirar cada vencimento isoladamente e depois em sequência. Reagregar GEX, participação bruta, paredes de calls/puts e curva por spot. Identificar inversão de regime. Separar remoção estática, passagem de tempo e hipótese de rolagem. Exibir concentração de gamma por faixa de dias restantes e GEX bruto/dia somente para prazo positivo.
- [ ] Reproduzir em 16/12 pelo cálculo legado informado, com tolerância de R$ 0,02 mi, líquido −31,06 mi, bruto 1.239,63 mi, compensação 97,49% e líquido +13,36 mi sem 18/dez. Não exigir igualdade entre gamma informado e reprecificado.

### 06 · Estabilidade do Gamma Flip

Alterar `bova11_market_gamma.py`, `bova11_tex_dex_vex.py`, `bova11_exposure_scenarios.py` e `tests/test_bova11_gamma_core.py`.

- [ ] Reutilizar `find_profile_roots` na curva agregada de GEX(S), nunca na sequência de strikes ou na média dos flips. Refinar a grade junto aos cruzamentos. Preservar todas as raízes e destacar a mais próxima do spot, com desempate pelo menor valor.
- [ ] Mostrar distância em R$ e 100 × (spot/flip − 1), inclinação local, elasticidade S × GEX′/GEX e deslocamento D−1→D. Suprimir elasticidade quando |líquido| ≤ 1% do bruto, regra inicial explícita. Parear raízes por proximidade e sentido de cruzamento, marcando aparecimento e desaparecimento.
- [ ] Medir dispersão entre modelos e choques de IV, tempo e OI dos maiores strikes. Testar curva sem raiz, tangência sem mudança de sinal, duas raízes, lacuna e troca da raiz mais próxima. Distinguir fora da faixa de dados insuficientes.

### 07 · Atribuição diária

Criar `scripts/bova11_attribution.py`, `tests/test_exposure_attribution.py`. Consumir em `bova11_diagnostico_4d.py` e `bova11_insights_auto.py`.

- [ ] Parear universo comum D−1/D. Contabilizar entradas e saídas confirmadas separadamente. Falha de coleta invalida atribuição completa. Reutilizar a decomposição de Delta do Trade Score apenas como conferência.
- [ ] Para spot, OI, IV e tempo avaliar as 16 combinações D−1/D em carteira comum. Calcular Shapley pela média das contribuições marginais nas 24 ordens. Fixar pesos e carregamento ou explicitar suas mudanças em ponte separada. Mostrar resíduos de fonte e modelo.
- [ ] Verificar que contribuições, mudanças de universo e resíduos reconciliam a variação total a centavos antes do arredondamento visual. Testar alteração exclusiva de OI, interação spot/IV e vencimento ausente.

### 08 · Simulador de hedge

Alterar `bova11_exposure_scenarios.py`, `bova11_tex_dex_vex.py` e `tests/test_exposure_scenarios.py`.

- [ ] Reprecificar 7 movimentos de −3% a +3% em passos de 1%, IV −2/0/+2 p.p. e horizontes D a D+3 pregões. Congelar inventário inicial, retirar séries após vencimento e sinalizar que exercício e rolagem não estão simulados.
- [ ] Mostrar hedge incremental em cotas = −(DEX final em cotas − DEX inicial em cotas) e em reais pelo spot simulado. Não somar Gamma, Vanna e Charm novamente. Identificar células incompletas. Sem choque em D deve retornar zero para carteira completa.

## P2 — Fluxo, liquidez e volatilidade

### 09 · Rolagem, paredes e risco de concentração

Criar `scripts/bova11_position_changes.py` e `tests/test_position_changes.py`. Integrar `bova11_chain_oi_changes.py`, `bova11_gravity.py`, `bova11_oi_stats_light.py` e `bova11_max_pain.py`.

- [ ] Alocar reduções de OI contra aumentos em prazos posteriores do mesmo lado. Priorizar mesmo strike, depois menor distância ao forward e prazo mais próximo. Consumir cada saldo uma vez. Mostrar quantidade compatível, fração da redução, deslocamento de strike e exposição transferida sob hipótese. Queda de 500 mil e alta de 450 mil geram no máximo 450 mil candidatos, ou 90%. Não atribuir identidade.
- [ ] Separar paredes por OI e por exposição. Medir sessões consecutivas no topo, velocidade em R$/pregão e distância ao spot. Reiniciar sequência em lacuna. Para surpresa de ΔOI usar mediana e MAD das 20 sessões anteriores comparáveis por lado, prazo e distância ao forward. MAD zero ou janela curta produz N/D.
- [ ] Mostrar spread relativo ao ponto médio, fração do OI cotado e mudança diária. Cotação unilateral não é spread zero. Medir pin risk pela fração de OI e gamma bruto em ±1 intervalo de strike do spot por vencimento, com distância ao strike dominante. Validar contra frequência histórica de fechamento nessa faixa antes de chamar o indicador de probabilidade.
- [ ] Testar duas origens competindo por um destino, cotação cruzada, parede empatada e série que expirou. Reutilizar HHI, Gini e entropia atuais, sem duplicar cartões.

### 10 · Termo, assimetria e prêmio de volatilidade

Alterar `bova11_iv_surface.py`, `bova11_skew_history.py`, `bova11_quant_institucional.py`, `bova11_feature_build.py`. Criar `tests/test_volatility_term.py`.

- [ ] Usar IV decimal e anos coerentes. Por par de vencimentos no mesmo log(K/F), calcular volatilidade forward = √[(σ₂²T₂−σ₁²T₁)/(T₂−T₁)]. Rejeitar T₂ ≤ T₁ e numerador negativo com aviso. Curva plana de 20% deve produzir 20%.
- [ ] Interpolar por Delta comparável. RR25 = IV call +0,25 − IV put −0,25. BF25 = média das duas IVs − IV ATM. Sem pontos que envolvam o Delta desejado, exibir N/D. Para IVs de 22%, 26% e ATM de 21%, esperar −4 e +3 p.p.
- [ ] Mostrar movimento de uma volatilidade padrão aproximado S × IV ATM × √T em reais e percentual. Não chamar a banda de intervalo garantido. Separar prêmio histórico de variância implícita menos realizada **subsequente** no mesmo prazo, disponível apenas após maturação, do diferencial corrente IV menos volatilidade passada.
- [ ] Calcular correlação de retornos logarítmicos do spot com mudanças da IV ATM a prazo constante em 20 e 60 pares completos. Série constante resulta em N/D. Preservar IV Rank de 365 dias e mínimo de 20 sessões anteriores. Verificar que dados futuros não alteram o painel de D.

## P3 — Pesquisa e validação

### 11 · Distribuição neutra ao risco

Criar `scripts/bova11_implied_distribution.py` e `tests/test_implied_distribution.py`. Exibir em `bova11_quant_institucional.py`.

- [ ] Selecionar calls europeias comparáveis por vencimento com preços confiáveis, strikes ordenados e cobertura dos dois lados do forward. Ajustar preços decrescentes e convexos dentro das ofertas. Se inviável, registrar motivo e suprimir a distribuição.
- [ ] Aplicar Breeden–Litzenberger com inclinações em passos desiguais e desconto consistente. Reportar massa coberta e limites de cauda. Não renormalizar artificialmente uma faixa truncada. Liberar percentis, assimetria e excedência de strikes ou do flip fixado em D apenas quando identificáveis. Separar medida neutra ao risco de frequência realizada.
- [ ] Conferir com preços europeus sintéticos de volatilidade constante em grade crescente. Verificar massas não negativas, convergência dos percentis e rejeição de cadeia esparsa ou incompatível. Nunca preencher uma cadeia inteira com o mesmo modelo e apresentar a distribuição como informação independente.

### 12 · Backtest, regimes e critérios de promoção

Criar `scripts/bova11_exposure_backtest.py`, `tests/test_exposure_backtest.py` e relatório `docs/validacao_exposicoes_4d.md`. Reutilizar `bova11_forecast_models.py`, `bova11_forecast_ledger.py` e `bova11_feature_build.py`.

- [ ] Reconstituir cronologicamente cada sessão com dados disponíveis até D. Ocultar gregas isoladas, blocos de strikes e vencimentos inteiros, removendo também duplicatas e fontes auxiliares que revelariam a resposta. Reproduzir o padrão de 17/12 em dias completos. Comparar IV anterior, interpolação e modelo combinado.
- [ ] Registrar cobertura recuperada, erro absoluto e ponderado por OI das gregas, erro das exposições normalizado pelo bruto, sinal, erro do flip em reais e taxa de divergência sobre existência de raiz. Comparar flips com a curva de referência não mascarada sob a mesma convenção. Estratificar por liquidez, fonte, distância e prazo, destacando D0/D1. Mostrar tamanho da amostra e abstenções.
- [ ] Em janelas walk-forward expansivas, separar treino, calibração e teste. Excluir alvos ainda não maturados e sobrepostos à janela de teste. Avaliar volatilidade futura, continuação/reversão, movimento após cruzamento do flip e proximidade das paredes no vencimento. Comparar contra frequência histórica, convenção atual e referências simples sem gregas.
- [ ] Avaliar Hidden Markov Model de dois estados usando retornos, volatilidade e mudanças de IV. Começar com a regra de regime existente como referência. Ajustar apenas no treino, ordenar estados por volatilidade e usar probabilidades filtradas até D. Se a amostra não suportar estabilidade entre janelas ou o ajuste não convergir, manter apenas a referência. Isolar dependência opcional da execução diária.
- [ ] Pré-registrar no relatório janelas, versões, sementes, metas e métrica principal antes de abrir o teste final. Para probabilidades realizadas usar Brier e calibração, para magnitudes usar erro absoluto. Comparar em datas comuns com intervalos de 95% por reamostragem em blocos. Promover apenas se a melhora sobre a referência for sustentada fora da amostra e sem perda de cobertura ocultada. Se inconclusivo manter experimental. Nunca treinar para reproduzir uma posição real de dealers não observada.

## Integração contínua

### 13 · Entrega nas abas e verificação final

Alterar `bova11_runner.py` somente se necessário para compartilhar premissas. Estender `tests/test_daily_integration.py`, `tests/test_4d_audit.py`, `tests/test_bova11_gamma_views.py` e `tests/test_validate_site.py`.

| Aba | Entrega principal |
|---|---|
| Diagnóstico 4D | Visões observada, estimada e combinada, cenário, cobertura, compensação e atribuição |
| Market Gamma | Flip, estabilidade, múltiplas raízes e retirada de vencimentos |
| GEX DEX VEX TEX CEX | Unidades, Vanna e Vega separados, matriz de hedge |
| GEX & MaxPain e Rankings | Mesma base de exposição, sinais e paredes identificados |
| Chain OI Changes e OI Stats | Rolagem possível, surpresa, cobertura e liquidez |
| Mapa Gravitacional e Max Pain Relevance | Persistência, migração e concentração próxima ao vencimento |
| Skew & IV History | Superfície, termo, RR25, BF25 e movimento esperado |
| Quant Institucional | Prêmio, correlação, distribuição e regimes |
| Insights e Trade Score | Explicação das mudanças, com sinais antigos preservados até validação |

- [ ] Em cada etapa comparar o mesmo recorte, unidade, versão e hipótese entre módulos isolados e runner. Bloquear total completo e classificação se faltar contribuição necessária. Exibir valores parciais com denominador explícito. Preservar data, tema claro/escuro, navegação, responsividade e funcionamento sem rede para os novos cálculos.
- [ ] Testar HTML com 16/12, 17/12 e uma sessão sintética sem IV e sem OI. Confirmar que não aparece dado antigo após falha. Medir tempo e tamanho antes/depois. Fazer simulações pesadas em Python e enviar somente resumos e grades necessários ao HTML.
- [ ] Executar os comandos abaixo. O teste de integração deve gerar as páginas em diretório temporário e invocar `scripts/bova11_validate_site.py --output <diretório> --ref-date <AAAA-MM-DD>` nesse diretório antes da limpeza. Esperar zero falhas novas, páginas válidas e nenhum arquivo de produção modificado.

```bash
python3 -m unittest discover -s tests -p 'test_daily_integration.py' -v
python3 -m unittest discover -s tests -p 'test_*.py'
git diff --check
git status --short
```

- [ ] Registrar no relatório comparação entre versões, premissas ainda não verificadas, disponibilidade por aba, custo computacional e instruções de reprodução. Manter cálculos experimentais fora do placar histórico e das recomendações. Para reversão, restaurar o consumidor anterior por commit de entrega, sem apagar dados ou sobrescrever séries antigas.
