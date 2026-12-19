"""Comparação de séries de opções e IV ATM para Rankings e Insights."""

from bova11_expiry_family import finite_number
from bova11_ingest import discover_session_files, ingest_session
from bova11_iv_surface import build_iv_surface
from bova11_tex_dex_vex import DEFAULT_RATE


def _clean_ticker(value):
    return str(value or '').strip().upper()


def _contract_key(expiry, side, ticker, strike):
    return (str(expiry or ''), str(side or ''), _clean_ticker(ticker), round(float(strike), 6))


def contract_series_from_session(session):
    """Séries laterais por (vencimento, lado, ticker, strike) da sessão ingerida."""
    result = {}
    for expiry in (session or {}).get('expiries', []):
        label = expiry.get('label')
        series = {}
        for row in expiry.get('records', []):
            strike = finite_number(row.get('strike'))
            if strike is None:
                continue
            for side in ('call', 'put'):
                ticker = _clean_ticker(row.get(f'{side}_ticker'))
                key = _contract_key(label, side, ticker, strike)
                series[key] = {
                    'oi': finite_number(row.get(f'{side}_oi')),
                    'volume': finite_number(row.get(f'{side}_volume')),
                }
        result[label] = series
    return result


def contract_series_from_rows(rows, volmap, expiry_label):
    """Fallback para chamadas diretas de build_exp_data com linhas já parseadas."""
    result = {}
    for row in rows or []:
        strike = finite_number(row.get('strike'))
        if strike is None:
            continue
        entry = (volmap or {}).get(strike) or {}
        for side, prefix in (('call', 'c'), ('put', 'p')):
            ticker = _clean_ticker(row.get(f'{prefix}_ticker'))
            key = _contract_key(expiry_label, side, ticker, strike)
            volume = finite_number(entry.get('cv' if side == 'call' else 'pv'))
            result[key] = {
                'oi': finite_number(row.get(f'{prefix}_oi')),
                'volume': volume,
            }
    return result


def _known_total(series, keys, field):
    if not keys:
        return 0.0
    values = [finite_number(series[key].get(field)) for key in keys]
    if any(value is None for value in values):
        return None
    return sum(values)


def build_comparable_summary(series_d, series_d1):
    """ΔOI/ΔVolume só entre séries pareadas; entradas/saídas ficam separadas."""
    series_d = series_d or {}
    series_d1 = series_d1 or {}
    d_count = len(series_d)
    d1_count = len(series_d1)
    base = {
        'basis': 'contracts',
        'identity': ['expiry', 'side', 'ticker', 'strike'],
        'd_series': d_count,
        'd1_series': d1_count,
        'comparable_series': 0,
        'comparable_with_oi': 0,
        'comparable_with_volume': 0,
        'entered_series': None,
        'exited_series': None,
        'entered_oi': None,
        'exited_oi': None,
        'entered_volume': None,
        'exited_volume': None,
        'delta_oi': None,
        'delta_volume': None,
        'missing_oi_series': 0,
        'missing_volume_series': 0,
        'coverage': None,
        'partial': True,
        'missing_data': True,
        'status': 'unavailable',
        'source': 'observed',
        'reason': None,
        'note': 'Entradas e saídas da amostra não são fluxo; ausência não é zero.',
    }
    if d_count == 0:
        base['reason'] = 'sem séries observadas em D'
        base['label'] = '0 de 0 séries comparáveis (Indisponível)'
        return base
    if d1_count == 0:
        base['reason'] = 'sem séries observadas em D-1'
        base['label'] = f'0 de {d_count} séries comparáveis (Indisponível)'
        return base

    keys_d = set(series_d)
    keys_d1 = set(series_d1)
    common = keys_d & keys_d1
    entered = keys_d - keys_d1
    exited = keys_d1 - keys_d
    delta_oi = delta_volume = 0.0
    oi_pairs = volume_pairs = 0
    missing_oi = missing_volume = 0
    for key in common:
        oi1 = finite_number(series_d1[key].get('oi'))
        oi2 = finite_number(series_d[key].get('oi'))
        if oi1 is None or oi2 is None:
            missing_oi += 1
        else:
            delta_oi += oi2 - oi1
            oi_pairs += 1
        vol1 = finite_number(series_d1[key].get('volume'))
        vol2 = finite_number(series_d[key].get('volume'))
        if vol1 is None or vol2 is None:
            missing_volume += 1
        else:
            delta_volume += vol2 - vol1
            volume_pairs += 1

    coverage = round(len(common) / d_count, 6) if d_count else None
    missing_data = bool(missing_oi or missing_volume)
    sample_partial = len(common) < d_count or bool(exited)
    base.update({
        'comparable_series': len(common),
        'comparable_with_oi': oi_pairs,
        'comparable_with_volume': volume_pairs,
        'entered_series': len(entered),
        'exited_series': len(exited),
        'entered_oi': _known_total(series_d, entered, 'oi'),
        'exited_oi': _known_total(series_d1, exited, 'oi'),
        'entered_volume': _known_total(series_d, entered, 'volume'),
        'exited_volume': _known_total(series_d1, exited, 'volume'),
        'delta_oi': round(delta_oi, 6) if oi_pairs else None,
        'delta_volume': round(delta_volume, 6) if volume_pairs else None,
        'missing_oi_series': missing_oi,
        'missing_volume_series': missing_volume,
        'coverage': coverage,
        'partial': missing_data or sample_partial,
        'missing_data': missing_data,
        'status': 'ok' if common else 'unavailable',
        'reason': None if common else 'nenhuma série comparável entre D-1 e D',
        'label': f'{len(common)} de {d_count} séries comparáveis' + (' (parcial)' if missing_data or sample_partial else ''),
    })
    return base


def aggregate_comparable_summaries(summaries):
    """Consolida resumos comparáveis por vencimento sem perder parciais."""
    items = [item for item in (summaries or []) if isinstance(item, dict)]
    if not items:
        return {
            'basis': 'contracts', 'd_series': 0, 'd1_series': 0, 'comparable_series': 0,
            'comparable_with_oi': 0, 'comparable_with_volume': 0,
            'entered_series': None, 'exited_series': None,
            'entered_oi': None, 'exited_oi': None, 'entered_volume': None, 'exited_volume': None,
            'delta_oi': None, 'delta_volume': None, 'missing_oi_series': 0, 'missing_volume_series': 0,
            'coverage': None, 'partial': True, 'missing_data': True, 'status': 'unavailable',
            'source': 'observed', 'reason': 'sem resumos comparáveis',
            'label': '0 de 0 séries comparáveis (Indisponível)',
            'note': 'Entradas e saídas da amostra não são fluxo; ausência não é zero.',
        }
    d_series = sum(item.get('d_series') or 0 for item in items)
    d1_series = sum(item.get('d1_series') or 0 for item in items)
    comparable = sum(item.get('comparable_series') or 0 for item in items)
    oi_pairs = sum(item.get('comparable_with_oi') or 0 for item in items)
    volume_pairs = sum(item.get('comparable_with_volume') or 0 for item in items)
    entered = sum(item.get('entered_series') or 0 for item in items)
    exited = sum(item.get('exited_series') or 0 for item in items)

    def combine_level(field):
        relevant = [item for item in items if (item.get('entered_series' if 'entered' in field else 'exited_series') or 0) > 0]
        if not relevant:
            return 0.0
        if any(item.get(field) is None for item in relevant):
            return None
        return sum(item.get(field) for item in relevant)

    delta_oi_values = [item.get('delta_oi') for item in items if item.get('delta_oi') is not None]
    delta_vol_values = [item.get('delta_volume') for item in items if item.get('delta_volume') is not None]
    delta_oi = round(sum(delta_oi_values), 6) if delta_oi_values else None
    delta_volume = round(sum(delta_vol_values), 6) if delta_vol_values else None
    missing_oi = sum(item.get('missing_oi_series') or 0 for item in items)
    missing_volume = sum(item.get('missing_volume_series') or 0 for item in items)
    missing_data = bool(missing_oi or missing_volume or any(item.get('missing_data') for item in items))
    has_previous = any((item.get('d1_series') or 0) > 0 for item in items)
    baseline_incomplete = any((item.get('d_series') or 0) > 0 and (item.get('d1_series') or 0) == 0 for item in items)
    unavailable = not has_previous or comparable == 0
    sample_partial = comparable < d_series or exited > 0 or entered > 0 or baseline_incomplete
    coverage = round(comparable / d_series, 6) if d_series else None
    reason = None
    if not has_previous:
        reason = 'sem séries observadas em D-1'
    elif comparable == 0:
        reason = 'nenhuma série comparável entre D-1 e D'
    elif baseline_incomplete:
        reason = 'vencimento sem base D-1 completa'
    return {
        'basis': 'contracts',
        'identity': ['expiry', 'side', 'ticker', 'strike'],
        'd_series': d_series,
        'd1_series': d1_series,
        'comparable_series': comparable,
        'comparable_with_oi': oi_pairs,
        'comparable_with_volume': volume_pairs,
        'entered_series': entered if has_previous and not baseline_incomplete else None,
        'exited_series': exited if has_previous and not baseline_incomplete else None,
        'entered_oi': combine_level('entered_oi') if has_previous and not baseline_incomplete else None,
        'exited_oi': combine_level('exited_oi') if has_previous and not baseline_incomplete else None,
        'entered_volume': combine_level('entered_volume') if has_previous and not baseline_incomplete else None,
        'exited_volume': combine_level('exited_volume') if has_previous and not baseline_incomplete else None,
        'delta_oi': delta_oi if has_previous else None,
        'delta_volume': delta_volume if has_previous else None,
        'missing_oi_series': missing_oi,
        'missing_volume_series': missing_volume,
        'coverage': coverage,
        'partial': unavailable or missing_data or sample_partial,
        'missing_data': missing_data,
        'status': 'unavailable' if unavailable else 'ok',
        'source': 'observed',
        'reason': reason,
        'label': f'{comparable} de {d_series} séries comparáveis' + ('' if unavailable else (' (parcial)' if missing_data or sample_partial else '')),
        'note': 'Entradas e saídas da amostra não são fluxo; ausência não é zero.',
    }


def estimate_call_iv_atm(surface, expiry_label, spot, radius=2.0):
    """Média de IV call a até R$2 do spot na superfície, separada do observado."""
    result = {
        'value': None, 'origin': 'unavailable', 'source': 'bova11_iv_surface.build_iv_surface',
        'method': None, 'methods': {}, 'origins': {}, 'points': 0, 'strikes': [],
        'radius': radius, 'spot': spot, 'reason': 'superfície indisponível',
    }
    if not surface or not surface.get('records') or spot is None:
        return result
    points = []
    for record in surface.get('records', []):
        if record.get('side') != 'call' or record.get('expiry') != expiry_label:
            continue
        strike = finite_number(record.get('strike'))
        iv = finite_number(record.get('iv_percent'))
        if strike is None or iv is None or abs(strike - float(spot)) > float(radius):
            continue
        points.append((strike, iv, record.get('iv_origin') or 'unknown', record.get('iv_method') or 'unknown'))
    if not points:
        result['reason'] = f'sem IV call estimável nos strikes a até R${radius:g} do spot'
        return result
    origins = {}
    methods = {}
    for _, _, origin, method in points:
        origins[origin] = origins.get(origin, 0) + 1
        methods[method] = methods.get(method, 0) + 1
    value = round(sum(item[1] for item in points) / len(points), 2)
    result.update({
        'value': value,
        'origin': 'estimated',
        'method': ','.join(sorted(methods)),
        'methods': methods,
        'origins': origins,
        'points': len(points),
        'strikes': sorted(item[0] for item in points),
        'reason': None,
    })
    return result


def build_session_iv_estimates(current_session, previous_session, current_iso, previous_iso,
                               spot, spot_d1):
    """Constrói a superfície como no research_detail 4D, sem alterar o observado."""
    estimates = {'current': {}, 'previous': {}, 'source': 'bova11_iv_surface.build_iv_surface',
                 'rate': DEFAULT_RATE, 'reason': None}
    if not current_session or not current_session.get('expiries'):
        estimates['reason'] = 'sessão atual indisponível para superfície de IV'
        return estimates
    try:
        prior = None
        if (previous_session and previous_iso and current_iso and previous_iso < current_iso
                and spot_d1 is not None):
            prior = build_iv_surface(
                previous_session, session_date=previous_iso, spot=spot_d1,
                rate=DEFAULT_RATE, allow_approximate=True,
            )
        surface = build_iv_surface(
            current_session, session_date=current_iso, spot=spot, rate=DEFAULT_RATE,
            allow_approximate=True, previous_records=prior,
            previous_session_date=previous_iso, previous_spot=spot_d1,
        )
    except Exception as exc:
        estimates['reason'] = f'falha ao construir superfície de IV: {exc}'
        return estimates
    estimates['coverage'] = surface.get('coverage')
    estimates['surface'] = surface
    labels = {expiry.get('label') for expiry in current_session.get('expiries', [])}
    if previous_session:
        labels |= {expiry.get('label') for expiry in previous_session.get('expiries', [])}
    labels.discard(None)
    for label in labels:
        estimates['current'][label] = estimate_call_iv_atm(surface, label, spot)
        if prior:
            estimates['previous'][label] = estimate_call_iv_atm(prior, label, spot_d1)
    return estimates


def load_session_for_scripts(session_iso, data_dir):
    if not session_iso:
        return None
    try:
        files = discover_session_files(session_iso, data_dir)
        if not files:
            return None
        return ingest_session(session_iso, files, data_dir)
    except Exception:
        return None


def summarize_call_iv_origins(rankings):
    buckets = {'observed': [], 'estimated': [], 'unavailable': []}
    details = []
    for key, r in rankings.items():
        origin = r.get('iv_c_atm_origin') or ('observed' if r.get('iv_c_atm') is not None else 'unavailable')
        value = r.get('iv_c_atm') if origin == 'observed' else r.get('iv_c_atm_estimated')
        label = {'observed': 'Observado', 'estimated': 'Estimado', 'unavailable': 'Indisponível'}.get(origin, 'Indisponível')
        if value is not None:
            buckets[origin].append(value)
        details.append({
            'key': key, 'name': r.get('name'), 'origin': origin, 'label': label,
            'value': value, 'observed': r.get('iv_c_atm'), 'estimated': r.get('iv_c_atm_estimated'),
            'method': r.get('iv_c_atm_method'), 'reason': r.get('iv_c_atm_reason'),
        })
    return {
        'observed_count': len(buckets['observed']),
        'estimated_count': len(buckets['estimated']),
        'unavailable_count': len(buckets['unavailable']),
        'observed_average': round(sum(buckets['observed']) / len(buckets['observed']), 2) if buckets['observed'] else None,
        'estimated_average': round(sum(buckets['estimated']) / len(buckets['estimated']), 2) if buckets['estimated'] else None,
        'details': details,
    }
