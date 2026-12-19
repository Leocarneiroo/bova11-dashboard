# API de inventário, cenários e hedge para integração no Diagnóstico 4D

Referência das tarefas 04, 05, 06 e 08 do plano `docs/superpowers/plans/2026-12-19-diagnostico-4d.md`.
Estas funções foram expostas sem editar `bova11_diagnostico_4d.py`, `bova11_exposures.py`,
`bova11_ingest.py` ou `bova11_shared.py`.

## Inventário e incerteza — `scripts/bova11_inventory.py`

- `historical_reference()` devolve as convenções históricas por indicador
  (`gex`, `dex_retail`, `vex`, `vega`, `tex`, `cex`) com pesos, unidade, fórmula e origem.
- `portfolios()` e `weights_for(nome_ou_dict)` devolvem carteiras coerentes:
  `reference` (call +1 / put −1), `inverted` (call −1 / put +1),
  `both_sold` (call −1 / put −1), `call_reduced_20`, `put_reduced_20` e
  `both_reduced_20` (reduções relativas de 20%).
- `apply_inventory_to_row(row, weights)` e `apply_inventory_profile(profile, weights)`
  aplicam os mesmos pesos de lado a todas as gregas de uma linha/lista de perfil
  existente (`gex`, `dex`, `dex_fm`, `vanna`, `vega`, `tex`, `cex`, com alias `vex`).
  Unidades: GEX R$/1%, DEX cotas (R$ = cotas × spot), Vanna cotas/1 p.p.,
  Vega R$/1 p.p., TEX R$/dia, CEX cotas/dia.
- `build_inventory_bundle(per_exp_rows, tag, spot, spot_range, weights=None,
  session_iso=None, rate=None)` devolve `by_expiry`, `aggregate`, `flips`,
  `flip`, `regime` e `weights` para a carteira escolhida.
- `build_flow_scenario(rows, prior_rows, forward=...)` cria o cenário
  exploratório de fluxo com `ΔOI`, volume, variação de IV, prêmio ajustado pelo
  Delta e distância ao forward. Sem sessão anterior ou forward retorna
  `available: False` com `reason`. Pesos ficam em `[-1, 1]`; coeficientes e
  sinais estão em `flow_scenario_metadata()`. OI e volume não identificam
  participante.
- `simulate_inventory_uncertainty(per_exp_rows, tag, spot, weights=None,
  session_iso=None, rate=None, n_sims=2000, seed=20261219, spot_grid=None)`:
  simula 2.000 carteiras separando `iv`, `weights` e `combined`, em faixas
  uniformes de estresse (`IV_STRESS_BAND_PP=(-2, +2)` p.p. e
  `WEIGHT_STRESS_BAND=(0.8, 1.0)` multiplicativo; não são probabilidade empírica).
  Retorna `by_source[origem][metrica]` com `percentiles` P10/P25/P50/P75/P90 e
  `signals` (`Long Gamma`, `Short Gamma`, `Neutro`), além de `roots` com
  `no_root`, `single_root`, `multiple_roots` e `flip_percentiles` condicionados
  a existir raiz na faixa; `stream_seeds` registra as sementes.
- `simulation_stability(primeira, segunda, tolerance=0.05)` compara simulações
  com n e 2n e devolve `stable` e `differences`.

Integração sugerida no 4D: no carregamento da sessão, normalizar linhas uma vez;
para cada aba/cenário chamar `build_inventory_bundle`/`apply_inventory_profile`
com o mesmo `weights_for(...)`; para o bloco de incerteza chamar
`simulate_inventory_uncertainty` uma vez e serializar o resumo (não recalcular
em JavaScript). Use `build_flow_scenario` somente quando houver `prior_rows` e
`forward`; caso contrário exibir o motivo de indisponibilidade.

## Compensação, retirada, flip e hedge — `scripts/bova11_exposure_scenarios.py`

- `compensation(legs)`: `1 - abs(sum(legs)) / sum(abs(legs))`; `None` para
  vazio, soma bruta zero ou perna ausente.
- `static_gex_scenario(chains, spot, session_iso=None)`: GEX estático por
  vencimento com bruto antes de agregar por strike, líquido, compensação,
  participação bruta/líquida, paredes call/put, concentração por faixa DTE e
  `gross_gex_per_day` apenas para prazo positivo.
- `removal_scenarios(chains, spot, session_iso=None, tag=None, rate=None,
  profile_by_exp=None)`: retirada isolada e sequencial, inversão de regime,
  curva por spot e efeitos separados em `effects.static_removal`,
  `effects.time_passage` e `effects.roll_hypothesis` (hipótese explícita).
- `find_profile_roots` (de `bova11_shared`) é reutilizado em `GEX(S)` agregado;
  `refine_profile_roots(profile, evaluator=None)` refina apenas junto aos
  cruzamentos. `flip_stability(profile, spot, gross=None, prev_profile=None,
  prev_spot=None, evaluator=None, refine=False)` devolve raízes, destaque da
  mais próxima (desempate pelo menor valor), distância em R$,
  `100*(spot/flip - 1)`, inclinação local, elasticidade `S*GEX'/GEX` com
  supressão quando `|líquido| <= 1% do bruto`, status
  (`ok`, `sem_raiz`, `fora_da_faixa`, `dados_insuficientes`) e pareamento.
- `pair_flip_roots(prev_profile, curr_profile, ...)` pareia por proximidade e
  sentido de cruzamento, marcando `paired`, `appeared` e `disappeared`.
- `model_flip_stability(per_exp_rows, tag, spot, ..., prev_per_exp_rows=None,
  prev_tag=None, prev_spot=None, prev_session_iso=None)` aplica o acima ao
  perfil modelado, com grade refinada.
- `flip_sensitivity(per_exp_rows, tag, spot, ...)` mede dispersão entre base,
  choques de IV (`iv_-2pp`, `iv_+2pp`), tempo (`time_before_1d`,
  `time_after_1d`), OI dos maiores strikes (`oi_top_minus_20pct`,
  `oi_top_plus_20pct`) e IV interpolada (`interpolated_iv`).
- `build_hedge_simulator(per_exp_rows, tag, spot, session_iso=None, rate=None,
  weights=None, ...)`: inventário congelado, 7 choques de spot (−3% a +3%),
  IV −2/0/+2 p.p. e D a D+3 pregões; retira séries após vencimento; entrega
  células com `hedge_cotas = -(DEX final - DEX inicial)`, `hedge_brl =
  hedge_cotas * spot_simulado`, `complete` e motivos; sinaliza que exercício
  antecipado e rolagem não são simulados e não ressoma Gamma/Vanna/Charm.

Integração sugerida no 4D: consumir `expiry_scenarios.static/removal`,
`flip_sensitivity` e `stability` no bloco de robustez; exibir `hedge` como
matriz por horizonte/choque de IV com células incompletas explícitas. O 4D
também pode importar `weights_for` para aplicar o mesmo inventário aos demais
cartões, respeitando a separação observado/estimado/combinado.
