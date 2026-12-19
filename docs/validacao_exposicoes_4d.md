# Validação das exposições do Diagnóstico 4D — backtest fora da amostra

**Versão do protocolo:** `exposure-backtest-v1` · **Versões congeladas:** `iv-prior-exact-v1`, `iv-local-interp-r5-v1`, `iv-combined-bisect-r5-term-prior-v1`, `hmm2-gauss-diag-em-v1`, `referencia-freq-v1`, `logistica-l2-c0.1-v1`, `rf-120-d3-leaf8-s42-v1`, `xgb-60-d2-lr0.04-s42-v1` · **Revisão base:** `4131095` (branch `feature/diagnostico-3d-exposicoes`, árvore compartilhada sem commit desta entrega) · **Corte de dados:** `2026-12-17` · **Semente principal:** `42`.

Este documento registra primeiro o protocolo e só depois os resultados. A execução é retrospectiva: a auditoria de 17/12/2026 e os relatórios de modelos já examinaram parte dos mesmos meses. Portanto, os resultados abaixo não são um teste prospectivo independente e nenhum modelo é promovido ao placar histórico ou às recomendações operacionais.

## 1. Pré-registro (escrito antes de abrir o teste final)

### 1.1 Dados e reconstrução cronológica

- Fonte de cadeias: arquivos `venc ... fechamento (...).csv` em `data/` lidos pelo `bova11_ingest.ingest_session` (reconciliação, família, OI, liquidez e IV por lado já existentes). Fonte de spot e retornos: `history/prices/bova11_2026-12-17.csv`, sem misturar spots manuais nem fontes futuras.
- Cada sessão é processada em ordem crescente de data; qualquer informação usada para prever ou reconstruir a sessão D vem de D ou de sessões anteriores. Preços e alvos com data posterior ao corte `2026-12-17` são excluídos.
- O padrão nativo de 17/12 (duas séries mensais com gregas e três semanais em layout de volume) é reproduzido em dias completos pelo padrão `pattern_17_12`: mantém gregas nas duas primeiras séries mensais e oculta todas as gregas das demais séries. A leitura nativa de 17/12 é diagnosticada à parte (vencimentos lidos e disponibilidade de gregas), sem presumir o layout.
- Duplicatas reconciliadas pelo `ingest_session` não são reintroduzidas. Ao ocultar uma perna, são removidos também gregas, IV, cotações XLSX/`last` auxiliares e qualquer fonte que revelaria a resposta; permanecem apenas OI, volume, bid/ask e metadados de liquidez.

### 1.2 Padrões de máscara e métodos de IV

- Padrões determinísticos (sem sorteio por sessão):
  - `isolated`: oculta as gregas/IV de uma perna em cada quatro pernas ordenadas (offset pelo dia da data);
  - `strikes`: oculta blocos de 3 strikes consecutivos a cada 8 strikes em cada vencimento;
  - `expiry`: oculta todos os campos de gregas/IV dos vencimentos de índice par (1º, 3º, 5º);
  - `pattern_17_12`: duas primeiras séries mensais preservadas, demais vencimentos ocultos (padrão de 17/12).
- Métodos de reconstrução de IV decimal (comparados no mesmo conjunto de pernas ocultas):
  - `prior`: IV observada na sessão anterior disponível para o mesmo `(vencimento, lado, strike)`;
  - `interpolation`: interpolação linear local entre strikes vizinhos do mesmo lado e vencimento, com distância máxima de R$ 5 entre strikes, usando `interpolate_profile_iv` existente;
  - `combined`: hierarquia (1) inversão por bisseção do preço médio bid/ask de opção europeia com limites de arbitragem e spread relativo ≤ 50%, (2) interpolação local R$ 5, (3) variância total entre prazos no mesmo log(K/F), (4) superfície anterior ajustada pela variação ATM comparável e (5) abstenção. Sem âncora confiável a IV fica ausente; nunca há extrapolação.
- Taxa livre de risco: `DEFAULT_RATE` de `bova11_tex_dex_vex` (13,75% a.a.), forward por paridade put-call via `derive_forward_from_rows`, com fallback explícito `q=0` quando a paridade falha.
- Gregas reconstruídas por Black-Scholes/Merton europeu com as funções compartilhadas (`bs_gamma`, `bs_delta`, `bs_theta_per_day`, `_bs_vega`). As gregas observadas do CSV são a referência de erro; gregas nunca são copiadas para a perna oculta.

### 1.3 Métricas de reconstrução e critérios

- Cobertura de IV: pernas ocultas com IV predita e IV observada / pernas ocultas com IV observada. Abstenções e motivos são contados separadamente.
- Erro absoluto das gregas (gamma, delta, vega, theta) e erro absoluto ponderado por OI das pernas com OI conhecido.
- Erro de exposição normalizado pelo bruto: `|líquido_estimado − líquido_referência| / Σ|contribuição_referência|` no universo coberto comum (GEX, DEX, VEX-legado de vega, TEX), com fração de bruto coberto e concordância de sinal reportadas; abstenção não é preenchida com zero silencioso.
- Gamma flip: curva GEX(S) no mesmo grid de spots para referência e estimado, raízes por `find_profile_roots`. Só compara flip/raiz quando ambas as curvas têm cobertura de OI por IV ≥ 50% das pernas com OI positivo; erro do flip em R$ é a diferença entre as raízes mais próximas do spot; divergência de existência de raiz é a fração de sessões avaliáveis em que uma curva tem raiz e a outra não.
- Estratificação de erros por liquidez da perna (`liquid` vs não líquida), fonte da IV de referência (`B3_CSV`, `XLSX`, desconhecida), distância ao forward (`|K/F − 1|`: ATM ≤ 2%, próximo ≤ 5%, asa > 5%) e prazo (`D0/D1` ≤ 1 dia, curto 2–7, médio 8–30, longo > 30), com destaque para D0/D1.

### 1.4 Walk-forward, metas, métricas principais e HMM

- Janelas expansivas sobre as sessões cronológicas: treino mínimo de 60 sessões; bloco de calibração de 20 sessões imediatamente anterior ao teste; blocos de teste de 15 sessões, avançando até o corte. Em cada dobra, treino e calibração só usam alvos com `target_date < primeira data do bloco de teste` e `target_date ≤ 2026-12-17`; alvos ainda não maturados são excluídos e contados à parte.
- A calibração ajusta uma transformação Platt (logística de 1 variável no logit) para probabilidades e uma escala linear sem intercepto para magnitudes, usando somente o bloco de calibração; com menos de 5 observações ou variabilidade nula, usa identidade.
- Metas e métricas principais pré-registradas:
  1. `volatilidade_futura`: magnitude `|retorno D→D+1|`; métrica principal **MAE**.
  2. `continuacao_reversao`: continuação se `retorno D` e `retorno D+1` tiverem o mesmo sinal; métrica principal **Brier**.
  3. `movimento_apos_flip`: magnitude `|retorno D→D+1|` nas datas em que o spot cruza a raiz de flip mais próxima (sinal de `spot − flip` muda entre D−1 e D); métrica principal **MAE**.
  4. `parede_no_vencimento`: fechamento do vencimento frente em até 1% do strike de maior OI dessa série na véspera; métrica principal **Brier**.
- Referências por meta: `historico` (frequência/média/mediana expansiva do treino), `convencao_atual` (regra de regime existente: GEX > 0 = Long Gamma, GEX < 0 = Short Gamma, condicionando a frequência/média ao regime observado no treino), referências simples sem gregas (`rv5_abs` de retornos passados ou distância histórica à parede/regime) e `hmm` quando estável. Para continuação/reversão entra também `modelo_direcional` (probabilidade de `Logística` de `bova11_forecast_models` convertida em probabilidade de continuação pelo sinal do retorno D).
- HMM: dois estados gaussianos com covariância diagonal sobre `ret_1d`, volatilidade realizada recente e mudança de IV ATM; ajuste Baum-Welch próprio em NumPy (semente 42, 3 inicializações determinísticas, tolerância 1e-6, máximo 200 iterações), treinado apenas no treino de cada dobra, estados ordenados por variância de retorno (baixa → alta) e probabilidades filtradas (forward, causais até D). A regra de regime existente é a referência. O HMM só é considerado estável se convergir em ≥ 80% das dobras e apresentar separação de variância entre estados em ≥ 80%; caso contrário, o relatório mantém apenas a referência e marca o HMM como não estável. O módulo é de pesquisa e não altera a execução diária.
- Comparação e promoção: candidatos e referência são comparados nas mesmas datas em que ambos têm previsão; intervalo de confiança de 95% pela reamostragem em blocos móveis de 5 observações, 1.000 reamostragens, semente 42. Para probabilidades, Brier menor é melhor e reporta-se calibração por 5 faixas e ECE; para magnitudes, MAE menor é melhor. Um candidato só seria promovido se a melhora sobre `historico` tivesse IC 95% inteiramente abaixo de zero e não houvesse perda de cobertura em relação à referência; caso contrário permanece experimental. Nenhum resultado altera placar, sinais ou histórico.

<!-- RESULTADOS -->

## 2. Resultados da reconstrução de IV, gregas, exposições e flip

Sessões descobertas: **159** · com preço: **159** · com vencimentos após ingestão: **159** · descartadas: **0**.

**17/12 nativo:** a ingestão atual leu 5 vencimentos (18 dez Mensal, 23 dez W4, 30 dez W5, 8 jan W1, 15 jan Mensal), 2 mensais com gregas; os semanais (23 dez W4, 30 dez W5, 8 jan W1) vieram do layout de volume sem gregas/IV — exatamente o padrão de 17/12. O mesmo padrão foi reproduzido nos dias completos pela máscara `pattern_17_12`.

### Máscara `isolated` — 155 sessões, 24322 pernas ocultas (4 sessões sem pernas elegíveis)

| Método | IV cob. | Abstenções c/ ref. | IV MAE (p.p.) | gamma MAE / OI | delta MAE / OI | vega MAE / OI | theta MAE / OI | GEX err | DEX err | VEX err | TEX err | flip erro R$ | div. raiz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| prior | 0.855 | 1881 | 8.76 | 0.0053 / 0.0060 | 0.0407 / 0.0393 | 1.7187 / 1.5125 | 0.0760 / 0.0619 | 0.0362 | 0.0129 | 0.0304 | 0.1089 | 1.107 | 0.028 |
| interpolation | 0.823 | 2291 | 4.14 | 0.0060 / 0.0067 | 0.0445 / 0.0422 | 1.8899 / 1.5751 | 0.0773 / 0.0621 | 0.0369 | 0.0127 | 0.0290 | 0.0995 | 0.843 | 0.047 |
| combined | 0.978 | 289 | 7.10 | 0.0053 / 0.0060 | 0.0439 / 0.0414 | 2.0000 / 1.6256 | 0.0847 / 0.0666 | 0.0421 | 0.0137 | 0.0381 | 0.1336 | 1.024 | 0.027 |

Cobertura média do bruto (GEX/DEX/VEX/TEX): prior: 0.954/0.926/0.950/0.951; interpolation: 0.950/0.914/0.945/0.950; combined: 0.989/0.973/0.986/0.986.

Concordância de sinal (GEX/DEX/VEX/TEX): prior: 0.892/0.973/1.000/1.000; interpolation: 0.889/0.974/1.000/1.000; combined: 0.865/0.994/1.000/0.987.

Método `combined` — cobertura/sinal: gex: cobertura 0.989, sinal 0.865 (n=155); dex: cobertura 0.973, sinal 0.994 (n=155); vex: cobertura 0.986, sinal 1.000 (n=155); tex: cobertura 0.986, sinal 0.987 (n=155).

Flip `combined`: 150 sessões avaliáveis de 155 (referência insuficiente em 5; método insuficiente em 5); cobertura média referência/método 0.810/0.838; divergências de existência 4 (0.027); erro mediano 0.376.

Motivos de abstenção (`combined`): `sem_iv_anterior` 6527.

### Máscara `strikes` — 155 sessões, 37464 pernas ocultas (4 sessões sem pernas elegíveis)

| Método | IV cob. | Abstenções c/ ref. | IV MAE (p.p.) | gamma MAE / OI | delta MAE / OI | vega MAE / OI | theta MAE / OI | GEX err | DEX err | VEX err | TEX err | flip erro R$ | div. raiz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| prior | 0.836 | 3318 | 9.16 | 0.0055 / 0.0060 | 0.0411 / 0.0390 | 1.7501 / 1.5021 | 0.0795 / 0.0653 | 0.0216 | 0.0170 | 0.0466 | 0.1561 | 1.334 | 0.041 |
| interpolation | 0.715 | 5773 | 4.70 | 0.0061 / 0.0069 | 0.0431 / 0.0409 | 1.8447 / 1.5401 | 0.0819 / 0.0712 | 0.0251 | 0.0145 | 0.0404 | 0.1460 | 1.277 | 0.062 |
| combined | 0.963 | 752 | 7.52 | 0.0052 / 0.0061 | 0.0432 / 0.0409 | 1.9729 / 1.6083 | 0.0901 / 0.0691 | 0.0197 | 0.0198 | 0.0598 | 0.1775 | 1.230 | 0.053 |

Cobertura média do bruto (GEX/DEX/VEX/TEX): prior: 0.931/0.882/0.922/0.928; interpolation: 0.872/0.812/0.857/0.872; combined: 0.979/0.953/0.974/0.979.

Concordância de sinal (GEX/DEX/VEX/TEX): prior: 0.919/0.980/1.000/1.000; interpolation: 0.947/0.974/1.000/1.000; combined: 0.961/0.994/1.000/1.000.

Método `combined` — cobertura/sinal: gex: cobertura 0.979, sinal 0.961 (n=155); dex: cobertura 0.953, sinal 0.994 (n=155); vex: cobertura 0.974, sinal 1.000 (n=155); tex: cobertura 0.979, sinal 1.000 (n=155).

Flip `combined`: 150 sessões avaliáveis de 155 (referência insuficiente em 5; método insuficiente em 2); cobertura média referência/método 0.810/0.853; divergências de existência 8 (0.053); erro mediano 0.521.

Motivos de abstenção (`combined`): `sem_iv_anterior` 10408, `sem_sessao_anterior` 8.

### Máscara `expiry` — 155 sessões, 61728 pernas ocultas (4 sessões sem pernas elegíveis)

| Método | IV cob. | Abstenções c/ ref. | IV MAE (p.p.) | gamma MAE / OI | delta MAE / OI | vega MAE / OI | theta MAE / OI | GEX err | DEX err | VEX err | TEX err | flip erro R$ | div. raiz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| prior | 0.851 | 5093 | 8.90 | 0.0054 / 0.0063 | 0.0382 / 0.0402 | 1.6412 / 1.5324 | 0.0861 / 0.0725 | 0.0314 | 0.0274 | 0.0784 | 0.2737 | 1.526 | 0.028 |
| interpolation | 0.000 | 34151 | — | — / — | — / — | — / — | — / — | — | — | — | — | — | — |
| combined | 0.930 | 2405 | 8.18 | 0.0053 / 0.0063 | 0.0406 / 0.0409 | 1.8894 / 1.5816 | 0.0923 / 0.0740 | 0.0276 | 0.0287 | 0.0926 | 0.2775 | 1.689 | 0.068 |

Cobertura média do bruto (GEX/DEX/VEX/TEX): prior: 0.911/0.839/0.896/0.899; interpolation: 0.419/0.417/0.414/0.415; combined: 0.967/0.927/0.961/0.958.

Concordância de sinal (GEX/DEX/VEX/TEX): prior: 0.912/0.953/1.000/0.993; interpolation: —/—/—/—; combined: 0.948/0.961/1.000/0.994.

Método `combined` — cobertura/sinal: gex: cobertura 0.967, sinal 0.948 (n=154); dex: cobertura 0.927, sinal 0.961 (n=155); vex: cobertura 0.961, sinal 1.000 (n=154); tex: cobertura 0.958, sinal 0.994 (n=154).

Flip `combined`: 148 sessões avaliáveis de 155 (referência insuficiente em 5; método insuficiente em 5); cobertura média referência/método 0.810/0.862; divergências de existência 10 (0.068); erro mediano 1.079.

Motivos de abstenção (`combined`): `sem_iv_anterior` 19619.

### Máscara `pattern_17_12` — 154 sessões, 37460 pernas ocultas (5 sessões sem pernas elegíveis)

| Método | IV cob. | Abstenções c/ ref. | IV MAE (p.p.) | gamma MAE / OI | delta MAE / OI | vega MAE / OI | theta MAE / OI | GEX err | DEX err | VEX err | TEX err | flip erro R$ | div. raiz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| prior | 0.814 | 3912 | 6.73 | 0.0079 / 0.0085 | 0.0499 / 0.0461 | 1.6532 / 1.4506 | 0.0998 / 0.0799 | 0.0235 | 0.0196 | 0.0314 | 0.1532 | 1.450 | 0.035 |
| interpolation | 0.000 | 21063 | — | — / — | — / — | — / — | — / — | — | — | — | — | — | — |
| combined | 0.923 | 1620 | 6.05 | 0.0072 / 0.0080 | 0.0502 / 0.0448 | 1.7827 / 1.3981 | 0.1006 / 0.0783 | 0.0176 | 0.0203 | 0.0355 | 0.1619 | 1.437 | 0.054 |

Cobertura média do bruto (GEX/DEX/VEX/TEX): prior: 0.930/0.905/0.937/0.936; interpolation: 0.629/0.679/0.717/0.649; combined: 0.979/0.958/0.980/0.980.

Concordância de sinal (GEX/DEX/VEX/TEX): prior: 0.932/0.973/1.000/1.000; interpolation: —/—/—/—; combined: 0.961/0.981/1.000/1.000.

Método `combined` — cobertura/sinal: gex: cobertura 0.979, sinal 0.961 (n=154); dex: cobertura 0.958, sinal 0.981 (n=154); vex: cobertura 0.980, sinal 1.000 (n=154); tex: cobertura 0.980, sinal 1.000 (n=154).

Flip `combined`: 149 sessões avaliáveis de 154 (referência insuficiente em 5; método insuficiente em 4); cobertura média referência/método 0.812/0.843; divergências de existência 8 (0.054); erro mediano 0.589.

Motivos de abstenção (`combined`): `sem_iv_anterior` 9736, `sem_sessao_anterior` 2.

### Estratificação — método `combined`, padrão `pattern_17_12`

| Dimensão | Faixa | Pernas | IV cob. | IV MAE (p.p.) | gamma MAE | gamma OI | delta MAE | vega MAE | theta MAE |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| liquidity | liquida | 14875 | 0.994 | 5.56 | 0.0069 | 0.0072 | 0.0444 | 1.5535 | 0.0922 |
| liquidity | nao_liquida | 22585 | 0.845 | 6.69 | 0.0075 | 0.0092 | 0.0562 | 2.0163 | 0.1093 |
| source_ref | B3_CSV | 21007 | 0.923 | 6.04 | 0.0079 | 0.0078 | 0.0500 | 1.6498 | 0.0991 |
| source_ref | XLSX | 56 | 0.946 | 11.24 | 0.0100 | 0.0137 | 0.1152 | 3.8881 | 0.2863 |
| source_ref | desconhecida | 16397 | — | — | 0.0056 | 0.0092 | 0.0503 | 2.0840 | 0.1031 |
| distance_bucket | ATM_ate_2pct | 5426 | 0.965 | 3.61 | 0.0149 | 0.0125 | 0.0482 | 0.8102 | 0.0956 |
| distance_bucket | asa_mais_5pct | 24154 | 0.893 | 8.00 | 0.0042 | 0.0040 | 0.0438 | 2.1784 | 0.0996 |
| distance_bucket | proximo_2_5pct | 7880 | 0.944 | 4.67 | 0.0083 | 0.0074 | 0.0662 | 1.6132 | 0.1066 |
| tenor_bucket | D0_D1 | 1912 | 0.898 | 15.66 | 0.0149 | 0.0174 | 0.0481 | 0.5734 | 0.4300 |
| tenor_bucket | curto_2_7 | 7184 | 0.918 | 9.03 | 0.0097 | 0.0109 | 0.0481 | 1.1371 | 0.1578 |
| tenor_bucket | longo_31_mais | 1190 | 0.613 | 8.18 | 0.0024 | 0.0022 | 0.0256 | 1.4782 | 0.0374 |
| tenor_bucket | medio_8_30 | 27174 | 0.935 | 4.34 | 0.0061 | 0.0062 | 0.0516 | 2.0550 | 0.0623 |

## 3. Resultados walk-forward (fora da amostra)

Sessões utilizáveis: **159** (2026-03-03 a 2026-12-17) · retornos maduros: **158** · continuação: **157** · cruzamentos de flip: **35** · eventos de vencimento: **34** · datas com flip: **144**.

### Meta `volatilidade_futura` — métrica principal **MAE** · eventos 158 · teste elegível 78 · pendentes 0

| Candidato | n | Cobertura | Abstenções | Métrica | ECE | Δ IC95% vs histórico | Decisão |
|---|---:|---:|---:|---:|---:|---|---|
| historico | 78 | 1.000 | 0 | 0.0089 | — | — | referencia |
| convencao_atual | 78 | 1.000 | 0 | 0.0090 | — | +0.0001 [-0.0001, 0.0004] | inconclusivo |
| sem_gregas | 78 | 1.000 | 0 | 0.0093 | — | +0.0004 [-0.0013, 0.0022] | inconclusivo |
| hmm | 58 | 0.744 | 20 | 0.0111 | — | +0.0012 [0.0003, 0.0024] | nao_promover |

HMM: 6/6 dobras convergiram; 6 com estados ordenados/separação; estável=True.

### Meta `continuacao_reversao` — métrica principal **Brier** · eventos 157 · teste elegível 77 · pendentes 0

| Candidato | n | Cobertura | Abstenções | Métrica | ECE | Δ IC95% vs histórico | Decisão |
|---|---:|---:|---:|---:|---:|---|---|
| historico | 77 | 1.000 | 0 | 0.2546 | 0.0261 | — | referencia |
| convencao_atual | 77 | 1.000 | 0 | 0.3771 | 0.3523 | +0.1225 [0.0232, 0.2222] | nao_promover |
| sem_gregas | 77 | 1.000 | 0 | 0.2673 | 0.1196 | +0.0127 [-0.0207, 0.0522] | inconclusivo |
| modelo_direcional | 66 | 0.857 | 11 | 0.2709 | 0.1101 | +0.0170 [-0.0237, 0.0629] | nao_promover |
| hmm | 57 | 0.740 | 20 | 0.3177 | 0.2244 | +0.0683 [0.0220, 0.1214] | nao_promover |

Faixas de calibração (previsto→observado): `historico` — 0.4-0.6: n=77 0.533→0.506 · `convencao_atual` — 0.0-0.2: n=20 0.031→0.400; 0.2-0.4: n=17 0.327→0.588; 0.4-0.6: n=21 0.467→0.667; 0.6-0.8: n=4 0.798→0.000; 0.8-1.0: n=15 0.995→0.467 · `sem_gregas` — 0.0-0.2: n=5 0.031→0.400; 0.2-0.4: n=20 0.358→0.550; 0.4-0.6: n=39 0.492→0.513; 0.6-0.8: n=13 0.669→0.462 · `modelo_direcional` — 0.2-0.4: n=18 0.294→0.444; 0.4-0.6: n=33 0.508→0.545; 0.6-0.8: n=15 0.688→0.467 · `hmm` — 0.0-0.2: n=7 0.177→0.714; 0.2-0.4: n=14 0.280→0.714; 0.4-0.6: n=21 0.470→0.476; 0.6-0.8: n=13 0.625→0.462; 0.8-1.0: n=2 0.856→0.500.

HMM: 6/6 dobras convergiram; 6 com estados ordenados/separação; estável=True.

### Meta `movimento_apos_flip` — métrica principal **MAE** · eventos 35 · teste elegível 12 · pendentes 0

| Candidato | n | Cobertura | Abstenções | Métrica | ECE | Δ IC95% vs histórico | Decisão |
|---|---:|---:|---:|---:|---:|---|---|
| historico | 12 | 1.000 | 0 | 0.0044 | — | — | referencia |
| convencao_atual | 12 | 1.000 | 0 | 0.0088 | — | +0.0043 [0.0004, 0.0085] | nao_promover |
| sem_gregas | 12 | 1.000 | 0 | 0.0116 | — | +0.0072 [0.0010, 0.0149] | nao_promover |

HMM: 3/4 dobras convergiram; 3 com estados ordenados/separação; estável=False.
HMM não atingiu o critério pré-registrado de estabilidade: prevalece apenas a referência.

### Meta `parede_no_vencimento` — métrica principal **Brier** · eventos 34 · teste elegível 20 · pendentes 0

| Candidato | n | Cobertura | Abstenções | Métrica | ECE | Δ IC95% vs histórico | Decisão |
|---|---:|---:|---:|---:|---:|---|---|
| historico | 20 | 1.000 | 0 | 0.1467 | 0.1501 | — | referencia |
| convencao_atual | 20 | 1.000 | 0 | 0.1596 | 0.1629 | +0.0130 [-0.0115, 0.0378] | inconclusivo |
| sem_gregas | 20 | 1.000 | 0 | 0.0954 | 0.0825 | -0.0513 [-0.1239, 0.0429] | inconclusivo |

Faixas de calibração (previsto→observado): `historico` — 0.2-0.4: n=20 0.300→0.150 · `convencao_atual` — 0.2-0.4: n=17 0.286→0.118; 0.4-0.6: n=3 0.467→0.333 · `sem_gregas` — 0.0-0.2: n=14 0.000→0.000; 0.6-0.8: n=3 0.750→0.333; 0.8-1.0: n=3 0.800→0.667.

HMM: 2/5 dobras convergiram; 2 com estados ordenados/separação; estável=False.
HMM não atingiu o critério pré-registrado de estabilidade: prevalece apenas a referência.

**Promoção:** nenhum candidato atendeu ao critério pré-registrado; todos permanecem experimentais.

## 4. Limitações e leitura

- **Retrospectivo:** a auditoria de 17/12 e os relatórios anteriores já examinaram parte da amostra; não é um teste prospectivo independente. Nenhum candidato é promovido ao placar ou às recomendações.
- **17/12 nativo:** a ingestão leu cinco vencimentos; os três semanais vieram do layout de volume sem gregas/IV e as duas mensais têm gregas. O padrão foi reproduzido também em dias completos pela máscara `pattern_17_12`; pernas ocultas já sem resposta observada não são contabilizadas como erro.
- **Gregas de referência:** as gregas observadas dos CSVs vêm do modelo do provedor (possivelmente americanas, outra taxa/forward); a reconstrução usa Black-Scholes/Merton europeu com taxa fixa e forward por paridade. O erro inclui, portanto, diferença de modelo, não só de IV.
- **Cobertura e abstenções:** IV observada falta em parte das pernas; os métodos não preenchem lacunas silenciosamente. O erro de exposição é calculado no universo coberto comum e a cobertura de bruto é exibida. O VEX segue a convenção legada de vega×OI (escala do provedor não confirmada).
- **Flips:** a curva de referência e a estimada usam a mesma convenção BS(S), mesma grade de spots e o mesmo limite de cobertura (≥ 50% do OI com IV). Sessões com cobertura insuficiente são abstenções, não divergências. O flip é uma raiz de GEX(S), não uma posição observada de dealers.
- **Walk-forward:** amostras de cruzamento de flip e de vencimento são pequenas; intervalos por blocos móveis não corrigem seleção retrospectiva nem múltiplas comparações. A calibração usa apenas 20 sessões por dobra; com poucos níveis brutos (por exemplo, regime Long/Short) o Platt pode ficar extremo e piorar ECE/Brier, o que é reportado sem promoção. O HMM é opcional e isolado da execução diária; se instável, apenas a referência permanece.
- **Sem dados de dealers:** o exercício valida utilidade condicional dos cenários, nunca acurácia de inventário real ou intenção de participantes.

## 5. Reprodução

```bash
python3 -m unittest discover -s tests -p 'test_exposure_backtest.py' -v
python3 scripts/bova11_exposure_backtest.py --report docs/validacao_exposicoes_4d.md
git diff --check
```
