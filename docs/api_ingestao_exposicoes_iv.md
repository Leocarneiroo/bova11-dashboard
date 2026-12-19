# API de ingestão, unidades/exposições e IV/gregas (tarefas 01–03)

Funções expostas para integração sem editar os geradores HTML.

## 1. Ingestão — `scripts/bova11_ingest.py` (+ `bova11_shared.py`)

- `discover_session_files(session, data_dir=None)` lista os CSVs principais
  (fechamento ou layout de volume) da sessão.
- `ingest_session(session, fnames, data_dir=None, max_rel_spread=0.50)` lê a
  sessão, detecta cabeçalho/largura **11 (volume), 21 e 23** independentemente
  do nome, reaproveita `read_volume_records` quando o arquivo principal é de
  volume, valida família/ano (inclusive dezembro/janeiro), reconcilia por
  sessão/vencimento/ticker/lado/strike e devolve:
  - `expiries`: por vencimento, `label`, `exp_date`, `exp_type`, `T`,
    `layout` (`volume`/`greeks`), `has_greeks`, `warnings` e `records`;
  - cada `record` traz os dois lados normalizados (`call_*`/`put_*`):
    `oi`, `bid`, `ask`, `volume`, gregas, `iv`, `_quote_valid`, `_liquid`,
    `_spread_rel`, `_iv_source`, `_price_origin`, `_price_age_days`,
    `conflict`/`conflict_fields` (conflito fica sinalizado e o campo nulo);
  - `diagnostics`: `layout_counts`, `empty_files`, `missing_greeks_files`,
    `missing_greeks_expiries`, `warnings`, rejeições, duplicatas e conflitos.
- `read_volume_records(path, exp_date, exp_type, stats=None)` lê o layout 11:
  strike no índice 5, volume/OI/bid/ask separados por lado.
- `reconcile_records(rows, stats=None)` conta repetição idêntica uma vez e
  zera campo conflitante com `conflict=True`.
- Em `bova11_shared.py`: `detect_b3_schema`, `b3_layout_kind`,
  `parse_b3_close_row`/`parse_b3_close_csv` (layouts 11/21/23), `bs_price`,
  `bs_vega`, `b3_holidays`, `is_b3_business_day`, `count_business_days`,
  `resolve_time_context` (D0, dias corridos/úteis, T em 365/252).
- `expiration_inventory(data_dir, tag, reference_date)` inclui vencimento
  ativo ausente versus D−1 com `close=None`.

Amostra fixa 17/12/2026: 5 vencimentos; três semanais em layout de volume com
41/40/30 strikes, 186 lados com OI positivo, soma de OI 64.594.946 e 12 lados
com OI positivo e `0 < bid <= ask` antes do filtro de spread.

## 2. Unidades e exposições — `scripts/bova11_exposures.py`

- `exposure_metadata()`: unidades canônicas versionadas
  (`EXPOSURE_VERSION = "exposures_v2"`) e legadas (`LEGACY_EXPOSURE_VERSION =
  "legacy_v1"`), `LEGACY_EXPOSURE_SPECS`, 16 combinações 4D legadas e cortes
  (`vex_high=5.0`, `tex_high=2.0`) sem transferir o corte de Vega para Vanna.
- Chaves canônicas: `gex_brl_per_pct`, `dex_shares` (cotas), `dex_brl` (R$),
  `vanna_per_pp` (cotas/p.p.), `vega_brl_per_pp` (R$/p.p.),
  `tex_brl_per_day`, `cex_shares_per_day`.
- `normalize_side_records(records, session_date=None, spot=None, rate=None,
  exercise_style="unknown", allow_approximate_greeks=False)`: registros por
  lado com data, vencimento, ticker, strike, OI, ofertas, **IV decimal**,
  gregas, fonte por campo, timestamp, ressalvas e origem
  (`observed`/`recalculated`/`imputed`).
- `normalize_session(session, fnames=None, data_dir=None, spot=None, ...)`:
  normaliza uma sessão completa (ex.: 5 vencimentos de 17/12/2026) e devolve
  o resultado de `ingest_session` + `side_records` +
  `side_records_by_expiry`.
- `signed_quantity(oi, multiplier=1.0, weight=1.0)` → `Q` assinado.
- `side_exposure_contributions(record, spot, multiplier=None, weight=1.0,
  scenario="base", version=...)` aplica as fórmulas canônicas por lado (sem
  reinverter put com Delta negativo).
- `aggregate_exposure(records, metric, spot, weights=None, ...)` devolve
  `value`, `partial`, `unit`, `scenario`, `version`, `complete`,
  `coverage_by_oi`, `coverage_by_count`, `covered_oi`, `known_oi`,
  `unknown_oi_count`, `missing_count`, `origins` e `components`.
- `combine_views(views)`: escolhe uma única origem por campo
  (`observed > recalculated > imputed`), registrando `field_origins`.
- `validate_series_conventions(records, spot=None, ...)` e
  `can_sum_metric(validation, metric)`: validam OI, fator de cotação,
  multiplicador, escala de Vega, base do Theta e estilo; inconclusivo mantém a
  unidade original e bloqueia soma incompatível. Para somar Vega ou Theta
  do fornecedor, passe a validação em `aggregate_exposure(..., validation=...)`.
  A versão legada permanece em unidades brutas. A carteira modelada calcula
  Vega e Theta diretamente com o modelo.
- `compact_exposure_summary(records, spot)` resume todas as métricas.

## 3. IV e gregas — `scripts/bova11_iv_surface.py`

- `bs_greeks(spot, strike, sigma, t, option_type, r=0, q=0)` (europeia;
  reutiliza `bova11_shared` e `_bs_vega` de `bova11_tex_dex_vex`) e
  `binomial_greeks(..., american=True, steps=200)` /
  `binomial_price` (CRR com exercício antecipado).
- `calculate_greeks(..., exercise_style="european", allow_approximate=False)`:
  `unknown` só calcula com `allow_approximate=True` e marca cenário aproximado.
  `delta`, `gamma`, `theta` (diário), `vega` (R$/1,00 de vol decimal),
  `vanna` (delta/1,00 de vol), `charm` (calendário; `cex = charm/365`).
- `quote_metrics(bid, ask, max_rel_spread=0.5)`, `arbitrage_bounds`,
  `invert_iv`/`implied_volatility` (bissecção, IV decimal, rejeita oferta
  cruzada/preço fora de limites/prazo zero).
- `build_iv_surface(records, session_date=None, spot=None, rate=0.0, q=0.0,
  previous_records=None, previous_session_date=None, previous_spot=None,
  atm_change=None, exercise_style="unknown", allow_approximate=False,
  max_rel_spread=0.5, max_strike_distance=5.0, steps=200)`:
  hierarquia CSV válido → XLSX da sessão → inversão por preço → interpolação
  local (mesmo lado/vencimento, vizinhos até R$ 5) → variância total entre
  prazos no mesmo `log(K/F)` → superfície anterior ajustada pela variação ATM.
  Preserva gregas válidas inclusive zero; registra `iv`, `iv_method`,
  `iv_origin`, `iv_age_days`, `iv_reason`, `iv_caveats`, `greeks`,
  `greek_sources` e `fields_origin`.
- `build_surface_from_session(session, fnames=None, data_dir=None, spot=None,
  **kwargs)` atalha ingestão + superfície.
- `apply_iv_stress(surface, relative=..., pp=...)` / `stress_estimated_iv`:
  estressa **somente** IV imputada, distinguindo choque relativo (±20%) de
  pontos percentuais. A superfície recalcula as gregas modeladas sob choque.
- `observed_iv_records(surface_or_records)` / `iv_rank_input`: apenas IV
  observada (CSV/XLSX), excluindo imputada/recalculada para IV Rank.

## 4. Consumidores auxiliares

- `bova11_feature_build.reliable_iv_value` exclui IV imputada/marcada como
  estimada; `build_session` mantém as colunas legadas `gex/dex/vex/tex`
  (`legacy_v1`) e acrescenta as canônicas versionadas, além de
  `oi_count_coverage`, `oi_known_value`, `oi_known_legs`, `oi_legs`.
- `bova11_greek_secondary.bs_secondary` reaproveita as gregas de
  `bova11_shared`, aceita `option_type/r/q` opcionais e expõe unidades
  explícitas preservando zeros válidos.

## 5. Auditoria da superfície usada no Diagnóstico 4D

Reprodução com o histórico local até 17/12/2026

```bash
.venv/bin/python scripts/bova11_exposure_backtest.py --audit-dashboard
```

A máscara `pattern_17_12` ocultou 21.063 IVs observadas em 152 pregões elegíveis.
A rotina da aba recuperou 20.081 (95,34%) e deixou 982 sem estimativa.
O erro absoluto médio foi de 5,81 pontos percentuais entre as recuperadas,
sem ponderação por OI. Cada pregão usa a sessão anterior sem imputação recursiva.
Esta auditoria complementar usa a superfície da aba e critérios de elegibilidade
próprios. O comparador `combined` do [protocolo original](validacao_exposicoes_4d.md)
admite reutilizar IV anterior sem ajuste quando falta a referência ATM.

Em 17/12, a cobertura de Gamma por OI passou de 69,9% informado para 99,7%
combinado. A cobertura mede a fração do OI com contribuição calculável.
O GEX permaneceu parcial e a simulação do flip ficou indisponível.
O cenário usa calls compradas e puts vendidas. As posições reais dos dealers
e a escala de Vega e Theta do fornecedor seguem sem confirmação externa.

Em uma execução local isolada do Diagnóstico de 17/12, com spots de R$ 161,05
e R$ 162,69, o HTML passou de 38.745 para 40.567 bytes e a geração de 0,164 s
para 0,328 s em relação ao commit 4131095. Essa medição única não inclui o
backtest nem representa sessões com simulação completa de inventário.
