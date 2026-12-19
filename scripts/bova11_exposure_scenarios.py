#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cenários de compensação, retirada de vencimentos, flip e hedge.

API pública (integração Market Gamma, Rankings/GEX, perfis GEX/DEX/VEX/TEX/CEX
e Diagnóstico 4D):

- ``compensation(legs)``: compensação = 1 − |soma| / soma dos módulos, antes de
  agregar por strike; qualquer perna ausente devolve ``None``.
- ``static_gex_scenario(chains, spot, session_iso=None)``: GEX estático por
  vencimento com líquido, bruto, compensação, paredes, participação e
  concentração por faixa de dias restantes; GEX bruto/dia só para prazo > 0.
- ``removal_scenarios(...)``: retirada isolada e sequencial de vencimentos,
  com inversão de regime e campos separados para remoção estática, passagem
  de tempo e hipótese de rolagem.
- ``refine_profile_roots``, ``flip_stability``, ``pair_flip_roots``,
  ``model_flip_stability`` e ``flip_sensitivity``: raízes na curva agregada
  GEX(S), refinamento junto aos cruzamentos, distância, inclinação,
  elasticidade com regra de supressão (|líquido| ≤ 1% do bruto), pares D−1→D
  e dispersão entre modelos/choques de IV, tempo e OI dos maiores strikes.
- ``build_hedge_simulator(...)``: reprecifica 7 choques de spot (−3% a +3%),
  IV −2/0/+2 p.p. e horizontes D a D+3 pregões; entrega hedge incremental em
  cotas e em reais, sem somar Gamma/Vanna/Charm novamente.

Unidades seguem os perfis existentes: GEX em R$ por 1% do spot, DEX em cotas
(a R$ = cotas × spot). Cenários de retirada/rolagem são hipóteses explícitas,
não previsão nem posição observada de dealers.
"""

from __future__ import annotations

import copy
import math
from datetime import date, datetime, timedelta
from math import fsum

from bova11_shared import (
    bs_delta,
    bs_gamma,
    is_b3_business_day,
    expiry_label_to_iso_nearest,
    find_profile_roots,
)
import bova11_inventory as inventory

ELASTICITY_SUPPRESSION_RATIO = 0.01
ROOT_PAIR_TOLERANCE_RATIO = 0.03
FLIP_REFINE_POINTS = 9

HEDGE_SPOT_SHIFTS = tuple(round(step * 0.01, 2) for step in range(-3, 4))
HEDGE_IV_SHIFTS_PP = (-2.0, 0.0, 2.0)
HEDGE_HORIZONS = (0, 1, 2, 3)

DTE_BUCKETS = (
    (0, 0, "D0"),
    (1, 7, "D1–D7"),
    (8, 30, "D8–D30"),
    (31, 60, "D31–D60"),
    (61, None, "D60+"),
)


# ---------------------------------------------------------------------------
# Compensação e GEX estático
# ---------------------------------------------------------------------------

def compensation(legs):
    """1 − |soma das pernas| / soma dos módulos; None se vazio, zero ou ausente."""
    if not legs or any(x is None for x in legs):
        return None
    gross = fsum(map(abs, legs))
    return 1 - abs(fsum(legs)) / gross if gross else None


def _finite(value):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _row_side(row, side, field):
    short = "c" if side == "call" else "p"
    long = "call" if side == "call" else "put"
    for key in (f"{short}_{field}", f"{long}_{field}", f"{short}{field}", f"{long}{field}"):
        if key in row:
            return row.get(key)
    return None


def _gex_side_value(oi, gamma, spot, side):
    oi = _finite(oi)
    if oi is None:
        return None
    if oi == 0:
        return 0.0
    gamma = _finite(gamma)
    if gamma is None or gamma < 0:
        return None
    value = gamma * oi * (float(spot) ** 2) * 0.01
    return value if side == "call" else -value


def _expiry_dte(label, session_iso):
    if not session_iso:
        return None
    expiry_iso = expiry_label_to_iso_nearest(label, session_iso)
    if not expiry_iso:
        return None
    try:
        return (date.fromisoformat(expiry_iso) - date.fromisoformat(session_iso)).days
    except ValueError:
        return None


def _bucket_label(dte):
    if dte is None:
        return "N/D"
    for low, high, label in DTE_BUCKETS:
        if dte >= low and (high is None or dte <= high):
            return label
    return "N/D"


def _chain_items(chains):
    if isinstance(chains, dict):
        return list(chains.items())
    return list(chains)


def _expiry_legs(label, rows, spot):
    legs = []
    for row in rows or []:
        strike = _finite(row.get("strike"))
        if strike is None:
            continue
        for side in ("call", "put"):
            oi = _row_side(row, side, "oi")
            gamma = _row_side(row, side, "gamma")
            value = _gex_side_value(oi, gamma, spot, side)
            legs.append({
                "expiry": label, "strike": strike, "side": side,
                "oi": _finite(oi), "gamma": _finite(gamma), "value": value,
            })
    return legs


def _summarize_legs(legs, session_iso=None, label=None):
    values = [leg["value"] for leg in legs]
    known = all(value is not None for value in values)
    net = fsum(values) if known else None
    gross = fsum(abs(value) for value in values) if known else None
    partial_net = fsum(value for value in values if value is not None)
    call_legs = [leg for leg in legs if leg["side"] == "call" and leg["value"] is not None]
    put_legs = [leg for leg in legs if leg["side"] == "put" and leg["value"] is not None]
    call_wall = max(call_legs, key=lambda leg: (abs(leg["value"]), leg["strike"])) if call_legs else None
    put_wall = max(put_legs, key=lambda leg: (abs(leg["value"]), leg["strike"])) if put_legs else None
    dte = _expiry_dte(label, session_iso) if label else None
    return {
        "label": label,
        "dte": dte,
        "net": net,
        "gross": gross,
        "partial": not known,
        "partial_net": partial_net if not known else None,
        "compensation": compensation(values),
        "n_legs": len(legs),
        "n_missing": sum(1 for value in values if value is None),
        "walls": {
            "call": {"strike": call_wall["strike"], "value": call_wall["value"]} if call_wall else None,
            "put": {"strike": put_wall["strike"], "value": put_wall["value"]} if put_wall else None,
        },
        "gross_gex_per_day": (gross / dte if gross is not None and dte is not None and dte > 0 else None),
        "expired_or_zero_tenor": bool(dte is not None and dte <= 0),
    }


def _regime(net):
    if net is None:
        return "Indisponível"
    return "Long Gamma" if net > 0 else "Short Gamma" if net < 0 else "Neutro"


def _regime_inverted(base_regime, remaining_regime):
    known = {"Long Gamma", "Short Gamma", "Neutro"}
    if base_regime not in known or remaining_regime not in known:
        return None
    return {base_regime, remaining_regime} == {"Long Gamma", "Short Gamma"}


def _regime_inversion_reason(base_regime, remaining_regime):
    known = {"Long Gamma", "Short Gamma", "Neutro"}
    if base_regime not in known:
        return "Regime base indisponível"
    if remaining_regime not in known:
        return "Regime remanescente indisponível"
    return None


def gamma_concentration_by_dte(expiry_summaries):
    buckets = {}
    for entry in expiry_summaries:
        bucket = _bucket_label(entry.get("dte"))
        item = buckets.setdefault(bucket, {
            "bucket": bucket, "expiries": [], "net_terms": [], "gross": 0.0,
            "gross_known": True, "gross_per_day_terms": [],
        })
        item["expiries"].append(entry["label"])
        if entry.get("net") is not None:
            item["net_terms"].append(entry["net"])
        if entry.get("gross") is not None:
            item["gross"] += entry["gross"]
        else:
            item["gross_known"] = False
        if entry.get("gross_gex_per_day") is not None:
            item["gross_per_day_terms"].append(entry["gross_gex_per_day"])
    order = [label for _, _, label in DTE_BUCKETS] + ["N/D"]
    output = []
    for bucket in order:
        if bucket not in buckets:
            continue
        item = buckets[bucket]
        output.append({
            "bucket": bucket,
            "expiries": item["expiries"],
            "net": fsum(item["net_terms"]) if len(item["net_terms"]) == len(item["expiries"]) else None,
            "gross": item["gross"] if item["gross_known"] else None,
            "gross_gex_per_day": fsum(item["gross_per_day_terms"]) if item["gross_per_day_terms"] else None,
            "positive_tenor_only": bucket != "D0" and bucket != "N/D",
        })
    return output


def static_gex_scenario(chains, spot, session_iso=None):
    """GEX estático por vencimento, bruto antes de agregar por strike."""
    items = _chain_items(chains)
    per_expiry = {}
    all_legs = []
    for label, rows in items:
        legs = _expiry_legs(label, rows, spot)
        all_legs.extend(legs)
        per_expiry[label] = _summarize_legs(legs, session_iso=session_iso, label=label)
    values = [leg["value"] for leg in all_legs]
    known = all(value is not None for value in values)
    net = fsum(values) if known else None
    gross = fsum(abs(value) for value in values) if known else None
    comp = compensation(values)
    participation = {}
    net_contribution = {}
    for label, entry in per_expiry.items():
        participation[label] = (100.0 * entry["gross"] / gross
                                if entry.get("gross") is not None and gross else None)
        net_contribution[label] = (100.0 * entry["net"] / net
                                   if entry.get("net") is not None and net not in (None, 0) else None)
    ordered_expiries = sorted(
        per_expiry.values(),
        key=lambda item: (item.get("dte") if item.get("dte") is not None else 10 ** 6, str(item["label"])),
    )
    return {
        "spot": float(spot),
        "session_iso": session_iso,
        "net": net,
        "gross": gross,
        "partial": not known,
        "n_missing": sum(1 for value in values if value is None),
        "compensation": comp,
        "compensation_pct": 100.0 * comp if comp is not None else None,
        "regime": _regime(net),
        "per_expiry": per_expiry,
        "expiries_ordered": [entry["label"] for entry in ordered_expiries],
        "gross_participation_pct": participation,
        "net_contribution_pct": net_contribution,
        "walls": {
            "call": max(
                (entry["walls"]["call"] for entry in per_expiry.values() if entry["walls"]["call"]),
                key=lambda item: abs(item["value"]), default=None),
            "put": max(
                (entry["walls"]["put"] for entry in per_expiry.values() if entry["walls"]["put"]),
                key=lambda item: abs(item["value"]), default=None),
        },
        "dte_buckets": gamma_concentration_by_dte(ordered_expiries),
        "units": "GEX em R$ por movimento de 1% do spot; bruto = soma dos módulos antes de agregar por strike",
    }


def _static_from_rows(chains, spot, session_iso):
    items = _chain_items(chains)
    all_legs = []
    per_expiry = {}
    for label, rows in items:
        legs = _expiry_legs(label, rows, spot)
        all_legs.extend(legs)
        per_expiry[label] = _summarize_legs(legs, session_iso=session_iso, label=label)
    values = [leg["value"] for leg in all_legs]
    known = all(value is not None for value in values)
    gross = fsum(abs(value) for value in values) if known else None
    call_walls = [entry["walls"]["call"] for entry in per_expiry.values() if entry["walls"]["call"]]
    put_walls = [entry["walls"]["put"] for entry in per_expiry.values() if entry["walls"]["put"]]
    return {
        "net": fsum(values) if known else None,
        "gross": gross,
        "compensation": compensation(values),
        "regime": _regime(fsum(values) if known else None),
        "partial": not known,
        "per_expiry": per_expiry,
        "walls": {
            "call": max(call_walls, key=lambda item: abs(item["value"]), default=None),
            "put": max(put_walls, key=lambda item: abs(item["value"]), default=None),
        },
        "gross_participation_pct": {
            label: (100.0 * entry["gross"] / gross
                    if entry.get("gross") is not None and gross else None)
            for label, entry in per_expiry.items()
        },
    }


def _repriced_model_net(remaining, tag, spot, session_iso, time_offset_days=0, rate=None):
    import bova11_tex_dex_vex as tex

    rate = tex.DEFAULT_RATE if rate is None else rate
    nets = []
    for label, rows in remaining:
        profile = tex.build_unified_spot_profile(
            rows, label, tag, [spot], spot_ref=spot, rate=rate,
            gamma_only=True, session_iso=session_iso, time_offset_days=time_offset_days,
        )
        if not profile:
            return None
        value = profile[0].get("gex_net")
        if value is None:
            return None
        nets.append(value)
    return fsum(nets) if nets else None


def removal_scenarios(chains, spot, session_iso=None, *, tag=None, rate=None,
                      profile_by_exp=None):
    """Retirada isolada/sequencial e efeitos separados (estático, tempo, rolagem)."""
    items = _chain_items(chains)
    base = static_gex_scenario(chains, spot, session_iso)
    ordered = sorted(
        items,
        key=lambda item: (
            _expiry_dte(item[0], session_iso) if _expiry_dte(item[0], session_iso) is not None else 10 ** 6,
            str(item[0]),
        ),
    )
    labels = [label for label, _ in ordered]
    individual = []
    for label, rows in ordered:
        remaining = [(other, other_rows) for other, other_rows in ordered if other != label]
        summary = _static_from_rows(remaining, spot, session_iso)
        removed_legs = _expiry_legs(label, rows, spot)
        removed = _summarize_legs(removed_legs, session_iso=session_iso, label=label)
        individual.append({
            "removed": label,
            "remaining": [other for other, _ in remaining],
            "net": summary["net"],
            "gross": summary["gross"],
            "compensation": summary["compensation"],
            "regime": summary["regime"],
            "regime_inverted": _regime_inverted(base["regime"], summary["regime"]),
            "removed_net": removed["net"],
            "removed_gross": removed["gross"],
            "walls": summary["walls"],
            "removed_walls": base["per_expiry"][label]["walls"] if label in base["per_expiry"] else None,
            "gross_participation_pct": summary["gross_participation_pct"],
            "per_expiry": summary["per_expiry"],
        })
    sequential = []
    remaining = list(ordered)
    for label, _ in ordered:
        remaining = [(other, rows) for other, rows in remaining if other != label]
        summary = _static_from_rows(remaining, spot, session_iso)
        sequential.append({
            "removed_sequence": labels[:len(sequential) + 1],
            "remaining": [other for other, _ in remaining],
            "net": summary["net"],
            "gross": summary["gross"],
            "compensation": summary["compensation"],
            "regime": summary["regime"],
            "regime_inverted": _regime_inverted(base["regime"], summary["regime"]),
            "walls": summary["walls"],
            "gross_participation_pct": summary["gross_participation_pct"],
        })
    # Curva por spot, quando os perfis modelados são fornecidos.
    curve_removal = {}
    if profile_by_exp:
        import bova11_tex_dex_vex as tex

        for label in labels:
            kept = [profile_by_exp[other] for other in labels if other != label and other in profile_by_exp]
            if not kept:
                curve_removal[label] = {"net_at_spot": None, "flips": [], "status": "sem dados suficientes"}
                continue
            aggregate = tex.aggregate_spot_profiles(kept)
            roots = find_profile_roots(aggregate)
            current = min(aggregate, key=lambda row: abs(row["spot"] - float(spot))) if aggregate else {}
            curve_removal[label] = {
                "net_at_spot": current.get("gex_net"),
                "flips": roots,
                "status": "ok" if roots or current else "dados insuficientes",
            }
    # Passagem de tempo: avança a sessão até o vencimento retirado e reprecifica os restantes.
    time_passage = {"method": "Avança a sessão pela quantidade de dias até o vencimento retirado e reprecifica os restantes com a mesma IV/OI.", "items": []}
    if tag and session_iso:
        for label, _ in ordered:
            dte = _expiry_dte(label, session_iso)
            if dte is None or dte <= 0:
                time_passage["items"].append({"removed": label, "net": None, "status": "prazo não positivo ou desconhecido"})
                continue
            remaining = [(other, rows) for other, rows in ordered if other != label]
            net = _repriced_model_net(remaining, tag, float(spot), session_iso, time_offset_days=dte, rate=rate)
            time_passage["items"].append({
                "removed": label, "days_elapsed": dte, "net": net,
                "regime": _regime(net), "status": "ok" if net is not None else "dados insuficientes",
            })
    else:
        time_passage["status"] = "indisponível sem tag/sessão para reprecificar"
    # Hipótese de rolagem: transfere as pernas do vencimento retirado para o próximo vencimento.
    roll = {"is_hypothesis": True, "method": "Hipótese exploratória: transfere OI/pernas do vencimento retirado para o próximo vencimento, sem alterar strikes nem IV.", "items": []}
    for index, (label, rows) in enumerate(ordered):
        remaining = [(other, list(other_rows)) for other, other_rows in ordered if other != label]
        next_label = labels[index + 1] if index + 1 < len(labels) else None
        rolled = None
        if next_label:
            for other, other_rows in remaining:
                if other == next_label:
                    other_rows.extend(list(rows))
                    rolled = next_label
                    break
            summary = _static_from_rows(remaining, spot, session_iso)
            roll["items"].append({
                "removed": label, "rolled_to": rolled, "net": summary["net"],
                "gross": summary["gross"], "regime": summary["regime"],
                "per_expiry": summary["per_expiry"], "is_hypothesis": True,
            })
        else:
            summary = _static_from_rows(remaining, spot, session_iso)
            roll["items"].append({
                "removed": label, "rolled_to": None, "net": summary["net"],
                "gross": summary["gross"], "regime": summary["regime"],
                "per_expiry": summary["per_expiry"], "is_hypothesis": True,
                "note": "Sem vencimento posterior; não há destino para rolagem.",
            })
    return {
        "base": base,
        "individual": individual,
        "sequential": sequential,
        "curve_removal": curve_removal,
        "effects": {
            "static_removal": "Retirada imediata das pernas do vencimento no spot atual.",
            "time_passage": time_passage,
            "roll_hypothesis": roll,
        },
        "dte_buckets": base["dte_buckets"],
    }


# ---------------------------------------------------------------------------
# Estabilidade do Gamma Flip
# ---------------------------------------------------------------------------

def _valid_curve(profile):
    rows = []
    for row in profile or []:
        spot = _finite(row.get("spot"))
        value = _finite(row.get("gex_net"))
        if spot is not None and value is not None:
            rows.append((spot, value))
    return sorted(rows)


def _interp_curve(curve, x):
    if not curve:
        return None
    xs = [point[0] for point in curve]
    if x < xs[0] or x > xs[-1]:
        return None
    for index in range(len(curve) - 1):
        x0, y0 = curve[index]
        x1, y1 = curve[index + 1]
        if x0 <= x <= x1:
            if x1 == x0:
                return y0
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return curve[-1][1]


def _local_slope(curve, x):
    if len(curve) < 2:
        return None
    xs = [point[0] for point in curve]
    if x < xs[0] or x > xs[-1]:
        return None
    for index in range(len(curve) - 1):
        x0, y0 = curve[index]
        x1, y1 = curve[index + 1]
        if x0 <= x <= x1 and x1 != x0:
            return (y1 - y0) / (x1 - x0)
    return None


def _root_brackets(profile):
    brackets = []
    previous = None
    zero_spots = []
    for row in sorted(profile or [], key=lambda item: item.get("spot", 0)):
        spot = _finite(row.get("spot"))
        value = _finite(row.get("gex_net"))
        if spot is None or value is None:
            previous = None
            zero_spots = []
            continue
        if value == 0:
            if previous is not None:
                zero_spots.append(spot)
            continue
        if previous is not None and previous[1] * value < 0:
            brackets.append((previous[0], previous[1], spot, value))
        previous = (spot, value)
        zero_spots = []
    return brackets


def refine_profile_roots(profile, evaluator=None, points_per_bracket=FLIP_REFINE_POINTS):
    """Raízes em GEX(S) agregado; refina a grade apenas junto aos cruzamentos."""
    roots = find_profile_roots(profile)
    if not roots or evaluator is None:
        return roots
    brackets = _root_brackets(profile)
    if not brackets:
        return roots
    fine_spots = set()
    points = max(int(points_per_bracket), 2)
    for x0, y0, x1, y1 in brackets:
        for index in range(1, points):
            fine_spots.add(round(x0 + (x1 - x0) * index / points, 8))
    if not fine_spots:
        return roots
    try:
        refined_rows = evaluator(sorted(fine_spots))
    except Exception:
        return roots
    merged = []
    for row in list(profile or []) + list(refined_rows or []):
        spot = _finite(row.get("spot"))
        value = _finite(row.get("gex_net"))
        if spot is not None:
            merged.append({"spot": spot, "gex_net": value})
    # Remove duplicatas mantendo a linha mais fina (mesmo spot).
    best = {}
    for row in merged:
        best[row["spot"]] = row
    return find_profile_roots([best[spot] for spot in sorted(best)])


def _crossing_direction(profile, root):
    for x0, y0, x1, y1 in _root_brackets(profile):
        lo, hi = min(x0, x1), max(x0, x1)
        if lo - 1e-6 <= root <= hi + 1e-6:
            if x1 < x0:
                x0, x1, y0, y1 = x1, x0, y1, y0
            return 1 if y1 > y0 else -1
    # Fallback pela inclinação local.
    curve = _valid_curve(profile)
    slope = _local_slope(curve, root)
    if slope is None:
        return None
    return 1 if slope > 0 else -1


def pair_flip_roots(prev_profile, curr_profile, prev_spot=None, curr_spot=None, tolerance=None):
    """Pareia raízes D−1→D por proximidade e sentido de cruzamento."""
    prev_roots = find_profile_roots(prev_profile)
    curr_roots = find_profile_roots(curr_profile)
    spot_ref = _finite(curr_spot) or _finite(prev_spot) or 100.0
    tol = (ROOT_PAIR_TOLERANCE_RATIO * spot_ref) if tolerance is None else float(tolerance)
    prev_items = [{"root": root, "direction": _crossing_direction(prev_profile, root), "used": False}
                  for root in prev_roots]
    curr_items = [{"root": root, "direction": _crossing_direction(curr_profile, root)}
                  for root in curr_roots]
    pairs = []
    for curr in curr_items:
        candidates = [
            (abs(curr["root"] - prev["root"]), index)
            for index, prev in enumerate(prev_items)
            if not prev["used"] and prev["direction"] == curr["direction"]
            and abs(curr["root"] - prev["root"]) <= tol
        ]
        if candidates:
            diff, index = min(candidates)
            prev_items[index]["used"] = True
            prev_root = prev_items[index]["root"]
            pairs.append({
                "status": "paired",
                "prev_root": prev_root,
                "curr_root": curr["root"],
                "direction": curr["direction"],
                "shift_brl": curr["root"] - prev_root,
                "shift_pct": 100.0 * (curr["root"] / prev_root - 1.0) if prev_root else None,
            })
        else:
            pairs.append({
                "status": "appeared",
                "prev_root": None,
                "curr_root": curr["root"],
                "direction": curr["direction"],
                "shift_brl": None,
                "shift_pct": None,
            })
    disappeared = [
        {"status": "disappeared", "prev_root": item["root"], "curr_root": None,
         "direction": item["direction"]}
        for item in prev_items if not item["used"]
    ]
    return {
        "prev_roots": prev_roots,
        "curr_roots": curr_roots,
        "pairs": pairs,
        "appeared": [pair["curr_root"] for pair in pairs if pair["status"] == "appeared"],
        "disappeared": [item["prev_root"] for item in disappeared],
        "tolerance_brl": tol,
    }


def flip_stability(profile, spot, *, gross=None, prev_profile=None, prev_spot=None,
                   evaluator=None, refine=False):
    """Métricas de estabilidade do flip na curva agregada GEX(S)."""
    spot = float(spot)
    curve = _valid_curve(profile)
    roots = refine_profile_roots(profile, evaluator=evaluator) if refine else find_profile_roots(profile)
    if not curve:
        return {
            "status": "dados_insuficientes",
            "reason": "Curva GEX(S) sem valores finitos.",
            "roots": [], "flip": None, "flips": [], "in_range": False,
        }
    low, high = curve[0][0], curve[-1][0]
    in_range = low <= spot <= high
    nearest = min(roots, key=lambda value: (abs(value - spot), value)) if roots else None
    root_details = []
    for root in roots:
        distance = root - spot
        root_details.append({
            "root": root,
            "distance_brl": distance,
            "distance_pct": 100.0 * (spot / root - 1.0) if root else None,
            "slope": _local_slope(curve, root),
            "crossing_direction": _crossing_direction(profile, root),
            "is_nearest": root == nearest,
        })
    spot_gex = _interp_curve(curve, spot)
    spot_slope = _local_slope(curve, spot)
    elasticity = None
    elasticity_suppressed = True
    suppression_reason = None
    if not in_range:
        suppression_reason = "Spot fora da faixa da curva."
    elif spot_gex is None or spot_slope is None:
        suppression_reason = "Curva insuficiente para derivada no spot."
    elif gross is None:
        suppression_reason = "Bruto indisponível para a regra de 1%."
    elif abs(spot_gex) <= ELASTICITY_SUPPRESSION_RATIO * abs(gross):
        suppression_reason = "|líquido| ≤ 1% do bruto (regra inicial explícita)."
    elif spot_gex == 0:
        suppression_reason = "GEX líquido zero no spot."
    else:
        elasticity = spot * spot_slope / spot_gex
        elasticity_suppressed = False
    if not in_range:
        status = "fora_da_faixa"
    elif roots:
        status = "ok"
    else:
        status = "sem_raiz"
    result = {
        "status": status,
        "in_range": in_range,
        "data_range": [low, high],
        "flip": nearest,
        "flips": roots,
        "nearest_tie_break": "menor valor quando a distância ao spot empata",
        "roots_detail": root_details,
        "spot_gex": spot_gex,
        "spot_slope": spot_slope,
        "gross": gross,
        "elasticity": elasticity,
        "elasticity_formula": "S × GEX′(S) / GEX(S)",
        "elasticity_suppressed": elasticity_suppressed,
        "elasticity_suppression_rule": "suprimir quando |líquido| ≤ 1% do bruto",
        "elasticity_suppression_reason": suppression_reason,
        "pairing": None,
    }
    if not roots and status == "sem_raiz":
        result["reason"] = "Cobertura disponível, mas GEX(S) não cruza zero na faixa."
    if prev_profile is not None:
        result["pairing"] = pair_flip_roots(prev_profile, profile, prev_spot=prev_spot, curr_spot=spot)
    return result


def _aggregate_profiles_for_spots(per_exp_rows, tag, spots, *, session_iso=None,
                                  rate=None, time_offset_days=0):
    import bova11_tex_dex_vex as tex

    rate = tex.DEFAULT_RATE if rate is None else rate
    profiles = []
    for label, rows in per_exp_rows.items():
        profiles.append(tex.build_unified_spot_profile(
            rows, label, tag, spots, spot_ref=spots[0] if spots else 0.0,
            rate=rate, session_iso=session_iso, time_offset_days=time_offset_days,
        ))
    return tex.aggregate_spot_profiles(profiles)


def _profile_and_flip(per_exp_rows, tag, spot, grid, *, session_iso=None, rate=None,
                      time_offset_days=0):
    import bova11_tex_dex_vex as tex

    rate = tex.DEFAULT_RATE if rate is None else rate
    profiles = []
    for label, rows in per_exp_rows.items():
        profiles.append(tex.build_unified_spot_profile(
            rows, label, tag, grid, spot_ref=spot, rate=rate,
            session_iso=session_iso, time_offset_days=time_offset_days,
        ))
    aggregate = tex.aggregate_spot_profiles(profiles)
    roots = find_profile_roots(aggregate)
    current = min(aggregate, key=lambda row: abs(row["spot"] - float(spot))) if aggregate else {}
    value = current.get("gex_net")
    coverage = current.get("iv_coverage", 0.0)
    if not profiles or all(not rows for rows in per_exp_rows.values()):
        return aggregate, {"status": "dados_insuficientes", "flip": None, "flips": [], "regime": "Indisponível", "net": None, "iv_coverage": 0.0}
    if coverage is None or coverage < 1.0:
        regime = "Indisponível"
    else:
        regime = "Long Gamma" if value is not None and value > 0 else "Short Gamma" if value is not None and value < 0 else "Neutro" if value == 0 else "Indisponível"
    return aggregate, {
        "status": "ok" if coverage is not None and coverage >= 1.0 else "cobertura_insuficiente",
        "flip": min(roots, key=lambda value: (abs(value - spot), value)) if roots else None,
        "flips": roots,
        "regime": regime,
        "net": value,
        "iv_coverage": coverage,
    }


def model_flip_stability(per_exp_rows, tag, spot, *, session_iso=None, rate=None,
                         prev_per_exp_rows=None, prev_tag=None, prev_spot=None,
                         prev_session_iso=None, refine=True):
    """Estabilidade do flip modelado, com grade refinada e pareamento D−1→D."""
    import bova11_tex_dex_vex as tex

    rate = tex.DEFAULT_RATE if rate is None else rate
    spot = float(spot)
    all_rows = [row for rows in per_exp_rows.values() for row in rows]
    grid = tex.build_spot_grid(all_rows, spot)
    aggregate, summary = _profile_and_flip(per_exp_rows, tag, spot, grid, session_iso=session_iso, rate=rate)
    if summary["status"] == "dados_insuficientes":
        return {"status": "dados_insuficientes", "reason": "Sem linhas para o perfil modelado.", "flip": None, "flips": []}

    def evaluator(fine_spots):
        return _aggregate_profiles_for_spots(per_exp_rows, tag, fine_spots, session_iso=session_iso, rate=rate)

    current_row = min(aggregate, key=lambda row: abs(row["spot"] - spot)) if aggregate else {}
    gross = current_row.get("gex_gross")
    if gross is None:
        # Fallback: soma dos módulos por lado no spot a partir das linhas.
        gross = _gross_gex_at_spot(per_exp_rows, tag, spot, session_iso=session_iso, rate=rate)
    prev_profile = None
    prev_effective_spot = None
    if prev_per_exp_rows:
        prev_tag = prev_tag or tag
        prev_effective_spot = float(prev_spot) if prev_spot is not None else spot
        prev_profiles = [
            tex.build_unified_spot_profile(
                rows, label, prev_tag, grid, spot_ref=prev_effective_spot, rate=rate,
                session_iso=prev_session_iso or session_iso,
            )
            for label, rows in prev_per_exp_rows.items()
        ]
        prev_profile = tex.aggregate_spot_profiles(prev_profiles)
    stability = flip_stability(
        aggregate, spot, gross=gross, prev_profile=prev_profile,
        prev_spot=prev_effective_spot, evaluator=evaluator if refine else None, refine=refine,
    )
    stability["model_summary"] = summary
    stability["grid_step"] = (grid[1] - grid[0]) if len(grid) > 1 else None
    return stability


def _gross_gex_at_spot(per_exp_rows, tag, spot, *, session_iso=None, rate=None):
    import bova11_tex_dex_vex as tex

    rate = tex.DEFAULT_RATE if rate is None else rate
    values = []
    for label, rows in per_exp_rows.items():
        profile = tex.build_unified_spot_profile(
            rows, label, tag, [spot], spot_ref=spot, rate=rate,
            gamma_only=True, session_iso=session_iso,
        )
        if not profile:
            return None
        row = profile[0]
        if row.get("gex_gross") is not None:
            values.append(row["gex_gross"])
            continue
        call, put = row.get("gex_call"), row.get("gex_put")
        if call is None and put is None:
            continue
        values.append(abs(call or 0.0) + abs(put or 0.0))
    return fsum(values) if values else None


def flip_sensitivity(per_exp_rows, tag, spot, *, session_iso=None, rate=None,
                     top_n=3, oi_shock=0.20, iv_shifts_pp=(-2.0, 2.0),
                     time_shifts_days=(-1, 1)):
    """Dispersão do flip entre modelos e choques de IV, tempo e OI dos maiores strikes."""
    import bova11_tex_dex_vex as tex

    rate = tex.DEFAULT_RATE if rate is None else rate
    spot = float(spot)
    all_rows = [row for rows in per_exp_rows.values() for row in rows]
    grid = tex.build_spot_grid(all_rows, spot)
    scenarios = {}

    def run(name, rows_map, time_offset_days=0):
        aggregate, summary = _profile_and_flip(
            rows_map, tag, spot, grid, session_iso=session_iso, rate=rate,
            time_offset_days=time_offset_days,
        )
        scenarios[name] = summary

    run("base", per_exp_rows)
    for shift in iv_shifts_pp:
        changed = {}
        for label, rows in per_exp_rows.items():
            out = []
            for row in rows:
                new_row = dict(row)
                for side in ("c", "p"):
                    key = f"{side}_iv"
                    value = _finite(row.get(key))
                    if value is not None and value > 0:
                        shifted = value + shift
                        new_row[key] = shifted if shifted > 0 else None
                out.append(new_row)
            changed[label] = out
        run(f"iv_{shift:+.0f}pp", changed)
    for offset in time_shifts_days:
        name = "time_after_1d" if offset > 0 else "time_before_1d"
        run(name, per_exp_rows, time_offset_days=offset)
    strike_oi = {}
    for rows in per_exp_rows.values():
        for row in rows:
            strike = _finite(row.get("strike"))
            if strike is None:
                continue
            total = 0.0
            known = False
            for side in ("c", "p"):
                value = _finite(row.get(f"{side}_oi"))
                if value is not None:
                    total += value
                    known = True
            if known:
                strike_oi[strike] = strike_oi.get(strike, 0.0) + total
    top_strikes = set(strike for strike, _ in sorted(strike_oi.items(), key=lambda item: (-item[1], item[0]))[:max(int(top_n), 1)])
    for direction, factor in (("minus", 1.0 - float(oi_shock)), ("plus", 1.0 + float(oi_shock))):
        changed = {}
        for label, rows in per_exp_rows.items():
            out = []
            for row in rows:
                new_row = dict(row)
                if _finite(row.get("strike")) in top_strikes:
                    for side in ("c", "p"):
                        key = f"{side}_oi"
                        value = _finite(row.get(key))
                        if value is not None:
                            new_row[key] = value * factor
                out.append(new_row)
            changed[label] = out
        run(f"oi_top_{direction}_{int(round(oi_shock * 100))}pct", changed)
    try:
        interpolated = {label: tex.interpolate_profile_iv(rows) for label, rows in per_exp_rows.items()}
        run("interpolated_iv", interpolated)
    except Exception:
        scenarios["interpolated_iv"] = {"status": "dados_insuficientes", "flip": None, "flips": []}
    finite = {name: entry["flip"] for name, entry in scenarios.items() if entry.get("flip") is not None}
    flips = list(finite.values())
    inversion = None
    base_flip = scenarios["base"].get("flip")
    if base_flip is not None:
        inversions = []
        for name, entry in scenarios.items():
            if name == "base" or entry.get("flip") is None:
                continue
            if base_flip == 0:
                continue
            inversions.append((name, 100.0 * (entry["flip"] / base_flip - 1.0)))
        inversion = [{"scenario": name, "shift_pct": shift} for name, shift in inversions]
    return {
        "spot": spot,
        "top_oi_strikes": sorted(top_strikes),
        "scenarios": scenarios,
        "flip_dispersion": {
            "min": min(flips) if flips else None,
            "max": max(flips) if flips else None,
            "range_brl": (max(flips) - min(flips)) if flips else None,
            "n_finite": len(flips),
            "n_scenarios": len(scenarios),
        },
        "inversion_vs_base_pct": inversion,
        "note": "Dispersão condicional entre modelos/choques; não é intervalo de confiança nem probabilidade.",
    }


# ---------------------------------------------------------------------------
# Cenários estimados — separados do observado, parciais com cobertura explícita
# ---------------------------------------------------------------------------

# Piso experimental comum ao Diagnóstico 4D e ao Market Gamma.
ESTIMATED_MIN_COVERAGE = 0.80
ESTIMATED_LABEL = "Estimado"
ESTIMATED_MODEL_INFORMED = "informed_bsm_gaps"
ESTIMATED_MODEL_UNIFORM = "bsm_uniform"
ESTIMATED_MODEL_ORDER = (ESTIMATED_MODEL_INFORMED, ESTIMATED_MODEL_UNIFORM)
ESTIMATED_ORIGIN = (
    "Cenário estimado, separado dos totais observados; não representa posição "
    "real de dealers nem inventário observado."
)
FLIP_AGREEMENT_TOLERANCE_RATIO = 0.01
FLIP_STABILITY_RANGE_RATIO = 0.05

ESTIMATED_MODEL_DEFINITIONS = {
    ESTIMATED_MODEL_INFORMED: {
        "title": "Gamma informado + lacunas BSM",
        "short_label": "Informado + BSM (lacunas)",
        "method": (
            "Mantém o Gamma informado fixo nas simulações de preço, tempo e IV. Nas lacunas "
            "com OI positivo usa Gamma BSM europeu com IV da superfície, q=0 e r=DEFAULT_RATE. "
            "Ausências permanecem nulas e reduzem a cobertura; não são imputadas como zero."
        ),
        "assumptions": [
            "Gamma informado mantido no valor observado em D ao simular GEX(spot).",
            "Lacunas BSM reprecificadas por spot com a mesma IV da superfície (inclui D−1 quando disponível).",
            "Pesos de lado call +1 / put −1 são hipótese de inventário, não posição real de dealers.",
        ],
    },
    ESTIMATED_MODEL_UNIFORM: {
        "title": "BSM uniforme (q=0)",
        "short_label": "BSM uniforme",
        "method": (
            "Recalcula Gamma por Black-Scholes/Merton europeu para todos os lados "
            "com IV da superfície, q=0 e r=DEFAULT_RATE, reprecificando por spot. "
            "Sem IV/OI conhecidos a contribuição fica ausente, com cobertura explícita."
        ),
        "assumptions": [
            "Todos os contratos são reprecificados com Gamma BSM e IV da superfície, inclusive D−1.",
            "q=0 e r=DEFAULT_RATE; ausências não viram zero.",
            "Pesos de lado call +1 / put −1 são hipótese de inventário, não posição real de dealers.",
        ],
    },
}


def _estimated_surface_records(surface_or_records):
    if isinstance(surface_or_records, dict):
        records = surface_or_records.get("records")
        if records is None:
            records = surface_or_records.get("contracts")
        return list(records or [])
    return list(surface_or_records or [])


def _estimated_observed_gamma(record):
    """Gamma informado do CSV B3; nunca aceita Gamma recalculado como informado."""
    candidate = _finite(record.get("informed_gamma"))
    if candidate is not None and candidate >= 0:
        return candidate
    raw = record.get("raw_greeks") if isinstance(record.get("raw_greeks"), dict) else {}
    sources = record.get("greek_sources") if isinstance(record.get("greek_sources"), dict) else {}
    origins = record.get("fields_origin") if isinstance(record.get("fields_origin"), dict) else {}
    raw_gamma = _finite(raw.get("gamma"))
    if raw_gamma is not None and raw_gamma >= 0:
        source = sources.get("gamma")
        origin = origins.get("gamma")
        if (not sources and not origins) or source == "input" or origin == "observed":
            return raw_gamma
    direct = _finite(record.get("gamma"))
    if direct is not None and direct >= 0:
        source = sources.get("gamma")
        origin = origins.get("gamma")
        if source in (None, "input") and origin in (None, "observed"):
            return direct
    return None


def _estimated_iv_decimal(record):
    for key in ("iv", "iv_decimal"):
        value = _finite(record.get(key))
        if value is not None:
            return value if value > 0 else None
    percent = _finite(record.get("iv_percent"))
    return percent / 100.0 if percent is not None and percent > 0 else None


def _estimated_T(record, session_iso):
    value = _finite(record.get("T"))
    if value is not None:
        return value
    exp_date = record.get("exp_date")
    if not exp_date or not session_iso:
        expiry = record.get("expiry") or record.get("expiry_label")
        if expiry and session_iso:
            exp_date = expiry_label_to_iso_nearest(expiry, session_iso)
    if exp_date and session_iso:
        try:
            return max((date.fromisoformat(str(exp_date)[:10])
                        - date.fromisoformat(str(session_iso)[:10])).days, 0) / 365.0
        except (TypeError, ValueError):
            return None
    return None


def collect_estimated_legs(surface_or_records, spot=None, *, session_iso=None):
    """Normaliza a superfície/registros para o cenário estimado.

    OI, Gamma informado e IV são lidos sem transformar ausência em zero.
    Vencimentos não positivos são excluídos do universo ativo.
    """
    surface = surface_or_records if isinstance(surface_or_records, dict) else {}
    records = _estimated_surface_records(surface_or_records)
    session = session_iso or surface.get("session")
    legs = []
    expired_expiries = set()
    invalid_count = 0
    for position, record in enumerate(records):
        if not isinstance(record, dict):
            invalid_count += 1
            continue
        strike = _finite(record.get("strike"))
        side = str(record.get("side") or "").strip().lower()
        if strike is None or strike <= 0 or side not in ("call", "put"):
            invalid_count += 1
            continue
        oi = _finite(record.get("oi"))
        if oi is not None and oi < 0:
            oi = None
        expiry = str(record.get("expiry") or record.get("expiry_label") or "").strip()
        exp_date = record.get("exp_date")
        dte = _expiry_dte(expiry, session) if expiry and session else None
        if dte is None and exp_date and session:
            try:
                dte = (date.fromisoformat(str(exp_date)[:10])
                       - date.fromisoformat(str(session)[:10])).days
            except (TypeError, ValueError):
                dte = None
        t_years = _estimated_T(record, session)
        if (dte is not None and dte <= 0) or (dte is None and t_years is not None and t_years <= 0):
            expired_expiries.add(expiry or str(exp_date or "expirado"))
            continue
        legs.append({
            "index": position,
            "expiry": expiry or (str(exp_date)[:10] if exp_date else f"exp_{position}"),
            "exp_date": str(exp_date)[:10] if exp_date else None,
            "expiry_dte": dte,
            "T": t_years,
            "strike": float(strike),
            "side": side,
            "oi": oi,
            "informed_gamma": _estimated_observed_gamma(record),
            "iv": _estimated_iv_decimal(record),
            "ticker": record.get("ticker"),
        })
    return {
        "legs": legs,
        "expired_expiries": sorted(expired_expiries),
        "invalid_records": invalid_count,
        "surface_session": session,
        "surface_coverage": surface.get("coverage"),
    }


def _estimated_grid(legs, spot):
    import bova11_tex_dex_vex as tex

    rows = [{"strike": leg["strike"]} for leg in legs]
    grid = list(tex.build_spot_grid(rows, float(spot))) if rows else [float(spot)]
    grid = sorted(set(float(value) for value in list(grid) + [float(spot)]))
    spot_index = min(range(len(grid)), key=lambda idx: (abs(grid[idx] - float(spot)), grid[idx]))
    return grid, spot_index


def _prepare_estimated_panels(legs, grid, *, rate, q, iv_shift_pp=0.0,
                              time_offset_days=0.0, oi_factors=None):
    factors = oi_factors or {}
    time_shift = float(time_offset_days or 0.0) / 365.0
    panels = []
    for idx, leg in enumerate(legs):
        factor = float(factors.get(idx, 1.0))
        t_orig = leg.get("T")
        t_sim = t_orig - time_shift if t_orig is not None else None
        expired = bool(t_sim is not None and t_sim <= 0.0)
        unknown_oi = leg.get("oi") is None
        informed_arr = bsm_arr = None
        oi = leg.get("oi")
        if not expired and not unknown_oi and oi is not None and oi > 0:
            oi_eff = oi * factor
            gamma_inf = leg.get("informed_gamma")
            if gamma_inf is not None and gamma_inf >= 0 and math.isfinite(gamma_inf):
                informed_arr = [
                    gamma_inf * oi_eff * (spot_value * spot_value) * 0.01
                    for spot_value in grid
                ]
            iv = leg.get("iv")
            if iv is not None and iv > 0 and t_sim is not None and t_sim > 0:
                sigma = iv + float(iv_shift_pp or 0.0) / 100.0
                if sigma > 0:
                    values = []
                    valid = True
                    for spot_value in grid:
                        gamma = bs_gamma(spot_value, leg["strike"], sigma, t_sim,
                                         r=rate, q=q)
                        if gamma is None or not math.isfinite(gamma):
                            valid = False
                            break
                        values.append(gamma * oi_eff * spot_value * spot_value * 0.01)
                    if valid:
                        bsm_arr = values
        panels.append({
            "leg": leg,
            "factor": factor,
            "t_sim": t_sim,
            "expired": expired,
            "unknown_oi": unknown_oi,
            "informed_arr": informed_arr,
            "bsm_arr": bsm_arr,
        })
    return panels


def _panel_selected_array(panel, model):
    if panel.get("expired") or panel.get("unknown_oi"):
        return None
    leg = panel["leg"]
    if leg.get("oi") == 0:
        return "zero"
    if model == ESTIMATED_MODEL_INFORMED:
        if panel.get("informed_arr") is not None:
            return panel["informed_arr"]
        if panel.get("bsm_arr") is not None:
            return panel["bsm_arr"]
        return None
    if panel.get("bsm_arr") is not None:
        return panel["bsm_arr"]
    return None


def _components_from_panels(panels, model, grid_len):
    call = [0.0] * grid_len
    put = [0.0] * grid_len
    call_abs = [0.0] * grid_len
    put_abs = [0.0] * grid_len
    covered_oi = known_oi = missing_oi = 0.0
    unknown_oi = 0
    active_known_legs = covered_legs = missing_legs = 0
    informed_legs = bsm_legs = zero_legs = 0
    informed_oi = bsm_oi = 0.0
    expired_expiries = set()
    for panel in panels:
        leg = panel["leg"]
        if panel["expired"]:
            expired_expiries.add(leg["expiry"])
            continue
        if panel["unknown_oi"]:
            unknown_oi += 1
            continue
        oi_eff = float(leg["oi"] or 0.0) * panel["factor"]
        active_known_legs += 1
        known_oi += oi_eff
        if leg["oi"] == 0:
            covered_legs += 1
            zero_legs += 1
            continue
        selected = _panel_selected_array(panel, model)
        if selected is None:
            missing_legs += 1
            missing_oi += oi_eff
            continue
        covered_legs += 1
        covered_oi += oi_eff
        if selected == "zero":
            zero_legs += 1
            continue
        if panel.get("informed_arr") is selected:
            informed_legs += 1
            informed_oi += oi_eff
        else:
            bsm_legs += 1
            bsm_oi += oi_eff
        if leg["side"] == "call":
            for i, value in enumerate(selected):
                call[i] += value
                call_abs[i] += abs(value)
        else:
            for i, value in enumerate(selected):
                put[i] += value
                put_abs[i] += abs(value)
    if unknown_oi:
        coverage = None
    elif known_oi > 0:
        coverage = covered_oi / known_oi
    elif active_known_legs > 0:
        coverage = 1.0 if missing_legs == 0 else 0.0
    else:
        coverage = None
    complete = bool(active_known_legs > 0 and missing_legs == 0 and unknown_oi == 0)
    coverage_by_count = (covered_legs / active_known_legs) if active_known_legs else None
    return {
        "call": call, "put": put, "call_abs": call_abs, "put_abs": put_abs,
        "covered_oi": covered_oi, "known_oi": known_oi, "missing_oi": missing_oi,
        "unknown_oi_count": unknown_oi,
        "active_known_legs": active_known_legs,
        "covered_legs": covered_legs,
        "missing_legs": missing_legs,
        "informed_legs": informed_legs, "bsm_legs": bsm_legs,
        "zero_oi_legs": zero_legs,
        "informed_oi": informed_oi, "bsm_oi": bsm_oi,
        "coverage": coverage,
        "coverage_by_count": coverage_by_count,
        "complete": complete,
        "expired_expiries": sorted(expired_expiries),
        "has_values": covered_legs > 0,
    }


def _profile_from_components(components, grid, weights=None):
    weights = inventory.weights_for(weights)
    call_weight, put_weight = weights.get("call"), weights.get("put")
    rows = []
    usable = (call_weight is not None and put_weight is not None
              and components.get("covered_legs", 0) > 0)
    for index, spot_value in enumerate(grid):
        if not usable:
            rows.append({
                "spot": float(spot_value), "gex_net": None, "gex_gross": None,
                "iv_coverage": components.get("coverage"),
            })
            continue
        net = (call_weight * components["call"][index]
               + put_weight * components["put"][index])
        gross = (abs(call_weight) * components["call_abs"][index]
                 + abs(put_weight) * components["put_abs"][index])
        rows.append({
            "spot": float(spot_value),
            "gex_net": net,
            "gex_gross": gross,
            "iv_coverage": components.get("coverage"),
        })
    return rows


def _estimated_wall(candidates):
    if not candidates:
        return None
    best = max(candidates, key=lambda item: (abs(item["value"]), item["strike"]))
    return {
        "strike": best["strike"],
        "value": best["value"],
        "side": best["side"],
    }


def _estimated_regime(net, coverage):
    if coverage is None or coverage < ESTIMATED_MIN_COVERAGE:
        return "Indisponível"
    return _regime(net)


def _summary_at_spot(panels, model, spot_index, spot, weights=None, session_iso=None):
    """Resumo estimado no spot; parcelas ausentes ficam nulas, nunca zero."""
    weights = inventory.weights_for(weights)
    call_weight, put_weight = weights.get("call"), weights.get("put")
    groups = {}
    net_terms = []
    gross_terms = []
    wall_candidates = {"call": [], "put": []}
    covered_oi = known_oi = missing_oi = 0.0
    unknown_oi = 0
    active_known_legs = covered_legs = missing_legs = 0
    informed_legs = bsm_legs = zero_legs = 0
    informed_oi = bsm_oi = 0.0
    expired_expiries = set()

    def ensure_group(label, dte):
        item = groups.get(label)
        if item is None:
            item = {
                "label": label,
                "dte": dte,
                "net_terms": [], "gross_terms": [],
                "walls_candidates": {"call": [], "put": []},
                "covered_oi": 0.0, "known_oi": 0.0, "missing_oi": 0.0,
                "unknown_oi_count": 0, "active_known_legs": 0,
                "covered_legs": 0, "missing_legs": 0, "zero_oi_legs": 0,
                "informed_legs": 0, "bsm_legs": 0,
                "informed_oi": 0.0, "bsm_oi": 0.0,
            }
            groups[label] = item
        return item

    for panel in panels:
        leg = panel["leg"]
        group = ensure_group(leg["expiry"], leg.get("expiry_dte"))
        if panel["expired"]:
            expired_expiries.add(leg["expiry"])
            continue
        if panel["unknown_oi"]:
            unknown_oi += 1
            group["unknown_oi_count"] += 1
            continue
        oi_eff = float(leg["oi"] or 0.0) * panel["factor"]
        active_known_legs += 1
        known_oi += oi_eff
        group["active_known_legs"] += 1
        group["known_oi"] += oi_eff
        side = leg["side"]
        side_weight = call_weight if side == "call" else put_weight
        if leg["oi"] == 0:
            value = 0.0
            source = "zero_oi"
            covered_legs += 1
            zero_legs += 1
            group["covered_legs"] += 1
            group["zero_oi_legs"] += 1
        else:
            selected = _panel_selected_array(panel, model)
            if selected is None or side_weight is None:
                missing_legs += 1
                missing_oi += oi_eff
                group["missing_legs"] += 1
                group["missing_oi"] += oi_eff
                continue
            covered_legs += 1
            covered_oi += oi_eff
            group["covered_legs"] += 1
            group["covered_oi"] += oi_eff
            if selected == "zero":
                value = 0.0
                source = "zero_oi"
                zero_legs += 1
                group["zero_oi_legs"] += 1
            else:
                value = side_weight * selected[spot_index]
                if panel.get("informed_arr") is selected:
                    source = "informed"
                    informed_legs += 1
                    informed_oi += oi_eff
                    group["informed_legs"] += 1
                    group["informed_oi"] += oi_eff
                else:
                    source = "bsm"
                    bsm_legs += 1
                    bsm_oi += oi_eff
                    group["bsm_legs"] += 1
                    group["bsm_oi"] += oi_eff
        net_terms.append(value)
        gross_terms.append(abs(value))
        group["net_terms"].append(value)
        group["gross_terms"].append(abs(value))
        candidate = {
            "strike": leg["strike"], "value": value, "side": side,
            "source": source, "expiry": leg["expiry"],
        }
        wall_candidates[side].append(candidate)
        group["walls_candidates"][side].append(candidate)

    def coverage_for(active, known, covered, missing, unknown):
        if unknown:
            return None
        if known > 0:
            return covered / known
        if active > 0:
            return 1.0 if missing == 0 else 0.0
        return None

    coverage = coverage_for(active_known_legs, known_oi, covered_oi,
                            missing_legs, unknown_oi)
    coverage_by_count = (covered_legs / active_known_legs) if active_known_legs else None
    complete = bool(active_known_legs > 0 and missing_legs == 0 and unknown_oi == 0)
    has_values = covered_legs > 0
    net = fsum(net_terms) if has_values else None
    gross = fsum(gross_terms) if has_values else None
    compensation_value = (1.0 - abs(net) / gross) if net is not None and gross else None
    if net is None:
        status = "dados_insuficientes"
    elif complete:
        status = "completo"
    else:
        status = "parcial"

    per_expiry = {}
    for label in sorted(groups, key=lambda key: (
            groups[key].get("dte") if groups[key].get("dte") is not None else 10 ** 6,
            str(key))):
        group = groups[label]
        g_has = group["covered_legs"] > 0
        g_net = fsum(group["net_terms"]) if g_has else None
        g_gross = fsum(group["gross_terms"]) if g_has else None
        g_cov = coverage_for(
            group["active_known_legs"], group["known_oi"], group["covered_oi"],
            group["missing_legs"], group["unknown_oi_count"],
        )
        g_complete = bool(group["active_known_legs"] > 0
                          and group["missing_legs"] == 0
                          and group["unknown_oi_count"] == 0)
        dte = group.get("dte")
        g_per_day = (g_gross / dte
                     if g_gross is not None and dte is not None and dte > 0 else None)
        per_expiry[label] = {
            "label": label,
            "estimate": True,
            "scenario_label": ESTIMATED_LABEL,
            "dte": dte,
            "net": g_net,
            "gross": g_gross,
            "compensation": (1.0 - abs(g_net) / g_gross if g_net is not None and g_gross else None),
            "regime": _estimated_regime(g_net, g_cov),
            "coverage": g_cov,
            "coverage_by_count": (group["covered_legs"] / group["active_known_legs"]
                                  if group["active_known_legs"] else None),
            "partial": not g_complete,
            "complete": g_complete,
            "status": ("dados_insuficientes" if not g_has else
                       "completo" if g_complete else "parcial"),
            "covered_oi": group["covered_oi"],
            "known_oi": group["known_oi"],
            "missing_oi": group["missing_oi"],
            "missing_legs": group["missing_legs"],
            "unknown_oi_count": group["unknown_oi_count"],
            "zero_oi_legs": group["zero_oi_legs"],
            "informed_legs": group["informed_legs"],
            "bsm_legs": group["bsm_legs"],
            "informed_oi": group["informed_oi"],
            "bsm_oi": group["bsm_oi"],
            "walls": {
                "call": _estimated_wall(group["walls_candidates"]["call"]),
                "put": _estimated_wall(group["walls_candidates"]["put"]),
            },
            "gross_gex_per_day": g_per_day,
            "positive_tenor_only": bool(dte is not None and dte > 0),
            "gross_participation_pct": (100.0 * g_gross / gross
                                        if g_gross is not None and gross else None),
            "net_contribution_pct": (100.0 * g_net / net
                                     if g_net is not None and net not in (None, 0) else None),
        }

    summary = {
        "label": ESTIMATED_LABEL,
        "scenario_label": ESTIMATED_LABEL,
        "estimate": True,
        "is_estimate": True,
        "spot": float(spot),
        "net": net,
        "gross": gross,
        "compensation": compensation_value,
        "compensation_pct": 100.0 * compensation_value if compensation_value is not None else None,
        "regime": _estimated_regime(net, coverage),
        "regime_is_estimated": True,
        "partial": not complete,
        "complete": complete,
        "status": status,
        "coverage": coverage,
        "coverage_by_count": coverage_by_count,
        "covered_oi": covered_oi,
        "known_oi": known_oi,
        "missing_oi": missing_oi,
        "unknown_oi_count": unknown_oi,
        "active_known_legs": active_known_legs,
        "covered_legs": covered_legs,
        "missing_legs": missing_legs,
        "informed_legs": informed_legs,
        "bsm_legs": bsm_legs,
        "zero_oi_legs": zero_legs,
        "informed_oi": informed_oi,
        "bsm_oi": bsm_oi,
        "expired_expiries": sorted(expired_expiries),
        "walls": {
            "call": _estimated_wall(wall_candidates["call"]),
            "put": _estimated_wall(wall_candidates["put"]),
        },
        "walls_partial": not complete,
        "per_expiry": per_expiry,
        "gross_participation_pct": {
            label: entry["gross_participation_pct"] for label, entry in per_expiry.items()
        },
        "net_contribution_pct": {
            label: entry["net_contribution_pct"] for label, entry in per_expiry.items()
        },
    }
    positive_entries = [entry for entry in per_expiry.values()
                        if entry.get("dte") is not None and entry["dte"] > 0]
    if positive_entries and all(entry.get("gross_gex_per_day") is not None
                                for entry in positive_entries):
        summary["gross_gex_per_day"] = fsum(entry["gross_gex_per_day"]
                                            for entry in positive_entries)
    else:
        summary["gross_gex_per_day"] = None
    summary["gross_gex_per_day_positive_tenor_only"] = True
    summary["dte_buckets"] = _estimated_dte_buckets(per_expiry)
    return summary


def _estimated_dte_buckets(per_expiry):
    grouped = {}
    for label, entry in per_expiry.items():
        bucket = _bucket_label(entry.get("dte"))
        grouped.setdefault(bucket, []).append((label, entry))
    order = [label for _, _, label in DTE_BUCKETS] + ["N/D"]
    output = []
    for bucket in order:
        entries = grouped.get(bucket)
        if not entries:
            continue
        values = [entry for _, entry in entries]
        all_net = all(entry.get("net") is not None for entry in values)
        all_gross = all(entry.get("gross") is not None for entry in values)
        net = fsum(entry["net"] for entry in values) if all_net else None
        gross = fsum(entry["gross"] for entry in values) if all_gross else None
        known_oi = fsum(entry.get("known_oi") or 0.0 for entry in values)
        covered_oi = fsum(entry.get("covered_oi") or 0.0 for entry in values)
        unknown_oi = sum(entry.get("unknown_oi_count") or 0 for entry in values)
        if unknown_oi:
            coverage = None
        elif known_oi > 0:
            coverage = covered_oi / known_oi
        else:
            coverage = None
        complete = all(entry.get("complete") for entry in values) and bool(values)
        positive = bucket not in ("D0", "N/D")
        if positive and values and all(entry.get("gross_gex_per_day") is not None
                                       for entry in values):
            gross_per_day = fsum(entry["gross_gex_per_day"] for entry in values)
        else:
            gross_per_day = None
        output.append({
            "bucket": bucket,
            "expiries": [label for label, _ in entries],
            "net": net,
            "gross": gross,
            "compensation": (1.0 - abs(net) / gross if net is not None and gross else None),
            "regime": _estimated_regime(net, coverage),
            "coverage": coverage,
            "partial": not complete,
            "complete": complete,
            "status": "completo" if complete else ("dados_insuficientes" if net is None else "parcial"),
            "gross_gex_per_day": gross_per_day,
            "positive_tenor_only": positive,
            "label": ESTIMATED_LABEL,
            "estimate": True,
        })
    return output


def _estimated_removal(panels, model, spot_index, spot, weights, session_iso, base_summary):
    entries = sorted(
        base_summary["per_expiry"].items(),
        key=lambda item: (item[1].get("dte") if item[1].get("dte") is not None else 10 ** 6,
                          str(item[0])),
    )
    def summarize_remaining(remaining_panels):
        if not remaining_panels:
            return dict(net=0.0, gross=0.0, regime="Neutro", complete=True,
                        partial=False, status="carteira_vazia", missing_legs=0,
                        unknown_oi_count=0, per_expiry={}, dte_buckets=[])
        return _summary_at_spot(remaining_panels, model, spot_index, spot, weights, session_iso)

    labels = [label for label, _ in entries]
    individual = []
    for label in labels:
        remaining_panels = [panel for panel in panels if panel["leg"]["expiry"] != label]
        remaining = summarize_remaining(remaining_panels)
        removed = base_summary["per_expiry"].get(label) or {}
        inverted = _regime_inverted(base_summary.get("regime"), remaining.get("regime"))
        reason = _regime_inversion_reason(base_summary.get("regime"), remaining.get("regime"))
        removed_gross_share = (100.0 * removed["gross"] / base_summary["gross"]
                               if removed.get("gross") is not None and base_summary.get("gross") else None)
        individual.append({
            "removed": label,
            "remaining": [other for other in labels if other != label],
            "label": ESTIMATED_LABEL,
            "estimate": True,
            "net": remaining.get("net"),
            "gross": remaining.get("gross"),
            "compensation": remaining.get("compensation"),
            "compensation_pct": remaining.get("compensation_pct"),
            "regime": remaining.get("regime"),
            "regime_inverted": inverted,
            "regime_inversion_status": "indeterminada" if inverted is None else ("invertido" if inverted else "nao_invertido"),
            "regime_inversion_reason": reason,
            "removed_net": removed.get("net"),
            "removed_gross": removed.get("gross"),
            "removed_compensation": removed.get("compensation"),
            "removed_regime": removed.get("regime"),
            "removed_walls": removed.get("walls"),
            "removed_gross_share_pct": removed_gross_share,
            "walls": remaining.get("walls"),
            "walls_partial": remaining.get("walls_partial"),
            "gross_participation_pct": remaining.get("gross_participation_pct"),
            "net_contribution_pct": remaining.get("net_contribution_pct"),
            "per_expiry": remaining.get("per_expiry"),
            "dte_buckets": remaining.get("dte_buckets"),
            "coverage": remaining.get("coverage"),
            "coverage_by_count": remaining.get("coverage_by_count"),
            "partial": remaining.get("partial"),
            "complete": remaining.get("complete"),
            "status": remaining.get("status"),
            "missing_legs": remaining.get("missing_legs"),
            "unknown_oi_count": remaining.get("unknown_oi_count"),
        })

    sequential = []
    remaining_panels = list(panels)
    removed_sequence = []
    for label in labels:
        remaining_panels = [panel for panel in remaining_panels
                            if panel["leg"]["expiry"] != label]
        removed_sequence.append(label)
        remaining = summarize_remaining(remaining_panels)
        inverted = _regime_inverted(base_summary.get("regime"), remaining.get("regime"))
        reason = _regime_inversion_reason(base_summary.get("regime"), remaining.get("regime"))
        sequential.append({
            "removed_sequence": list(removed_sequence),
            "remaining": [other for other in labels if other not in removed_sequence],
            "label": ESTIMATED_LABEL,
            "estimate": True,
            "net": remaining.get("net"),
            "gross": remaining.get("gross"),
            "compensation": remaining.get("compensation"),
            "compensation_pct": remaining.get("compensation_pct"),
            "regime": remaining.get("regime"),
            "regime_inverted": inverted,
            "regime_inversion_status": "indeterminada" if inverted is None else ("invertido" if inverted else "nao_invertido"),
            "regime_inversion_reason": reason,
            "walls": remaining.get("walls"),
            "gross_participation_pct": remaining.get("gross_participation_pct"),
            "coverage": remaining.get("coverage"),
            "coverage_by_count": remaining.get("coverage_by_count"),
            "partial": remaining.get("partial"),
            "complete": remaining.get("complete"),
            "status": remaining.get("status"),
        })
    return {
        "label": ESTIMATED_LABEL,
        "estimate": True,
        "method": "Retirada estática no spot atual; hipótese exploratória, não posição real de dealers.",
        "isolated": individual,
        "individual": individual,
        "sequential": sequential,
        "base_regime": base_summary.get("regime"),
        "effects": {
            "static_removal": "Retirada imediata do vencimento no spot atual, sem reprecificar os demais.",
            "time_passage": "Cenário separado em sensitivity (time_before_1d/time_after_1d).",
            "roll_hypothesis": "Não transferida automaticamente para outro vencimento neste cenário estimado.",
        },
    }


def estimated_static_removals(surface, spot, session_iso, rate):
    """Mesmo recorte do Market Gamma sem calcular a grade de spots no GEX Pro."""
    legs = collect_estimated_legs(surface, spot, session_iso=session_iso)["legs"]
    if not legs:
        return []
    panels = _prepare_estimated_panels(legs, [spot], rate=rate, q=0.0)
    weights = inventory.weights_for(None)
    result = []
    for model in ESTIMATED_MODEL_ORDER:
        base = _summary_at_spot(panels, model, 0, spot, weights, session_iso)
        removal = _estimated_removal(panels, model, 0, spot, weights, session_iso, base)
        result.append({"title": ESTIMATED_MODEL_DEFINITIONS[model]["title"],
                       "static": base, "removal": removal})
    return result


def _estimated_flip_result(profile, spot, gross, evaluator, summary):
    insufficient = (summary.get("coverage") or 0) < ESTIMATED_MIN_COVERAGE
    stability = flip_stability([] if insufficient else profile, spot, gross=gross,
                               evaluator=evaluator, refine=evaluator is not None)
    if insufficient:
        stability.update(status="cobertura_insuficiente", reason="Cobertura de OI insuficiente ou desconhecida.")
    result = dict(stability)
    result.update({
        "label": ESTIMATED_LABEL,
        "scenario_label": ESTIMATED_LABEL,
        "estimate": True,
        "is_estimate": True,
        "spot": float(spot),
        "coverage": summary.get("coverage"),
        "coverage_by_count": summary.get("coverage_by_count"),
        "partial": summary.get("partial"),
        "complete": summary.get("complete"),
        "regime": summary.get("regime"),
        "model_status": summary.get("status"),
        "note": (
            "Flip estimado em curva reprecificada; parcial quando a cobertura é "
            "incompleta e nunca substitui o flip observado."
        ),
    })
    if result.get("flip") is not None:
        result["nearest_flip"] = result["flip"]
    if result.get("flip") is None and not result.get("reason"):
        if summary.get("status") == "dados_insuficientes":
            result["reason"] = "Sem contribuições estimadas disponíveis para a curva GEX(S)."
        elif result.get("status") == "sem_raiz":
            result["reason"] = "Curva estimada não cruza zero na faixa."
    return result


def _make_estimated_evaluator(legs, model, weights, *, rate, q,
                              iv_shift_pp, time_offset_days, oi_factors):
    weights = inventory.weights_for(weights)

    def evaluator(spots):
        panels = _prepare_estimated_panels(
            legs, list(spots), rate=rate, q=q, iv_shift_pp=iv_shift_pp,
            time_offset_days=time_offset_days, oi_factors=oi_factors,
        )
        components = _components_from_panels(panels, model, len(spots))
        return _profile_from_components(components, list(spots), weights)

    return evaluator


def _slim_estimated_scenario(name, summary, flip_result, **extra):
    flips = list(flip_result.get("flips") or [])
    entry = {
        "scenario": name,
        "label": ESTIMATED_LABEL,
        "scenario_label": ESTIMATED_LABEL,
        "estimate": True,
        "is_estimate": True,
        "status": summary.get("status"),
        "flip_status": flip_result.get("status"),
        "flip": flip_result.get("flip"),
        "flips": flips,
        "root_count": len(flips),
        "multiple_roots": len(flips) >= 2,
        "roots_detail": flip_result.get("roots_detail") or [],
        "regime": summary.get("regime"),
        "net": summary.get("net"),
        "gross": summary.get("gross"),
        "compensation": summary.get("compensation"),
        "compensation_pct": summary.get("compensation_pct"),
        "coverage": summary.get("coverage"),
        "coverage_by_count": summary.get("coverage_by_count"),
        "partial": summary.get("partial"),
        "complete": summary.get("complete"),
        "missing_legs": summary.get("missing_legs"),
        "unknown_oi_count": summary.get("unknown_oi_count"),
        "expired_expiries": summary.get("expired_expiries") or [],
        "elasticity": flip_result.get("elasticity"),
        "elasticity_suppressed": flip_result.get("elasticity_suppressed"),
        "elasticity_suppression_reason": flip_result.get("elasticity_suppression_reason"),
        "reason": flip_result.get("reason"),
        "estimated_regime": summary.get("regime"),
    }
    entry.update(extra)
    return entry


def _stability_summary(entries, spot):
    finite = [(name, entry.get("flip")) for name, entry in entries.items()
              if entry.get("flip") is not None]
    flips = [value for _, value in finite]
    no_root = [name for name, entry in entries.items() if entry.get("flip") is None]
    multiple = [name for name, entry in entries.items()
                if len(entry.get("flips") or []) >= 2]
    regimes = sorted({entry.get("regime") for entry in entries.values()
                      if entry.get("regime") in ("Long Gamma", "Short Gamma", "Neutro")})
    missing_regimes = [name for name, entry in entries.items()
                       if entry.get("regime") not in ("Long Gamma", "Short Gamma", "Neutro")]
    if not flips:
        status = "indeterminada"
    elif len(regimes) > 1 or missing_regimes or no_root:
        status = "parcial"
    else:
        status = "estavel" if (max(flips) - min(flips)) <= FLIP_STABILITY_RANGE_RATIO * abs(float(spot)) else "instavel"
    return {
        "n_scenarios": len(entries),
        "n_finite_flips": len(finite),
        "flips": {name: value for name, value in finite},
        "flip_min": min(flips) if flips else None,
        "flip_max": max(flips) if flips else None,
        "flip_range_brl": (max(flips) - min(flips)) if flips else None,
        "flip_range_pct_spot": (100.0 * (max(flips) - min(flips)) / abs(float(spot))
                                if flips and spot else None),
        "no_root_scenarios": no_root,
        "multiple_root_scenarios": multiple,
        "regimes": regimes,
        "missing_regime_scenarios": missing_regimes,
        "regime_stable": bool(regimes) and not missing_regimes and len(regimes) == 1,
        "flip_stable": bool(flips) and (max(flips) - min(flips))
        <= FLIP_STABILITY_RANGE_RATIO * abs(float(spot)),
        "status": status,
        "tolerance_range_ratio": FLIP_STABILITY_RANGE_RATIO,
        "note": "Estabilidade condicional entre choques e hipóteses; não é probabilidade nem posição real de dealers.",
    }


def _compare_estimated_models(models, spot):
    names = list(models)
    regimes = {name: model.get("regime") for name, model in models.items()}
    known_regimes = {name: value for name, value in regimes.items()
                     if value in ("Long Gamma", "Short Gamma", "Neutro")}
    if len(known_regimes) < len(names):
        regime_agreement = None
    else:
        regime_agreement = len(set(known_regimes.values())) <= 1
    regime_divergent = bool(len(known_regimes) >= 2
                            and len(set(known_regimes.values())) > 1)
    flips = {name: model.get("flip") for name, model in models.items()}
    finite_flips = {name: value for name, value in flips.items() if value is not None}
    tolerance_brl = max(0.01, abs(float(spot)) * FLIP_AGREEMENT_TOLERANCE_RATIO) if spot else None
    flip_diff = flip_diff_pct = flip_agreement = None
    if len(finite_flips) == len(names) and len(finite_flips) >= 2:
        values = list(finite_flips.values())
        flip_diff = max(values) - min(values)
        flip_diff_pct = 100.0 * flip_diff / abs(float(spot)) if spot else None
        flip_agreement = flip_diff <= tolerance_brl
    agreement = False if (regime_agreement is False or flip_agreement is False) else (
        True if regime_agreement is True and flip_agreement is True else None)
    highlight = ""
    if regime_divergent:
        highlight = (
            "Divergência de regime entre modelos: "
            + " vs ".join(
                f"{ESTIMATED_MODEL_DEFINITIONS.get(name, {}).get('title', name)} "
                f"({name})={value}"
                for name, value in known_regimes.items()
            )
        )
    if flip_agreement is False:
        suffix = (f"flip difere em R$ {flip_diff:.2f} ({flip_diff_pct:.2f}% do spot)"
                  if flip_diff is not None else "flip difere entre modelos")
        highlight = (highlight + "; " + suffix) if highlight else ("Concordância de flip: " + suffix)
    return {
        "models": names,
        "regimes": regimes,
        "flips": flips,
        "regime_agreement": regime_agreement,
        "regime_divergent": regime_divergent,
        "flip_agreement": flip_agreement,
        "flip_diff_brl": flip_diff,
        "flip_diff_pct": flip_diff_pct,
        "flip_tolerance_brl": tolerance_brl,
        "agreement": agreement,
        "divergent": bool(regime_divergent or flip_agreement is False),
        "highlight": highlight,
        "label": ESTIMATED_LABEL,
        "estimate": True,
        "note": "Concordância entre cenários estimados separados; não valida posição real de dealers.",
    }


def oi_concentration_metrics(legs):
    """Concentração de OI observado (por strike, vencimento e lado)."""
    total_oi = fsum(float(leg["oi"]) for leg in legs
                    if leg.get("oi") is not None and leg["oi"] >= 0)
    unknown_oi_count = sum(1 for leg in legs if leg.get("oi") is None)
    by_strike = {}
    by_expiry = {}
    by_side = {}
    for leg in legs:
        oi = leg.get("oi")
        if oi is None or oi < 0:
            continue
        by_strike[leg["strike"]] = by_strike.get(leg["strike"], 0.0) + oi
        by_expiry[leg["expiry"]] = by_expiry.get(leg["expiry"], 0.0) + oi
        by_side[leg["side"]] = by_side.get(leg["side"], 0.0) + oi

    def ranked(mapping):
        return sorted(mapping.items(), key=lambda item: (-item[1], str(item[0])))

    strike_rows = [{
        "strike": strike, "oi": oi,
        "share": (oi / total_oi) if total_oi else None,
        "share_pct": (100.0 * oi / total_oi) if total_oi else None,
    } for strike, oi in ranked(by_strike)]
    expiry_rows = [{
        "expiry": expiry, "oi": oi,
        "share": (oi / total_oi) if total_oi else None,
        "share_pct": (100.0 * oi / total_oi) if total_oi else None,
    } for expiry, oi in ranked(by_expiry)]
    shares = [oi / total_oi for _, oi in ranked(by_strike)] if total_oi else []
    expiry_shares = [oi / total_oi for _, oi in ranked(by_expiry)] if total_oi else []
    return {
        "total_known_oi": total_oi,
        "unknown_oi_count": unknown_oi_count,
        "by_strike": strike_rows[:10],
        "top_strikes": [row["strike"] for row in strike_rows[:5]],
        "top_1_strike_share": shares[0] if shares else None,
        "top_3_strike_share": sum(shares[:3]) if shares else None,
        "top_5_strike_share": sum(shares[:5]) if shares else None,
        "hhi_strike": fsum(share * share for share in shares) if shares else None,
        "by_expiry": expiry_rows,
        "top_expiry_share": expiry_shares[0] if expiry_shares else None,
        "hhi_expiry": fsum(share * share for share in expiry_shares) if expiry_shares else None,
        "by_side": {
            side: {"oi": oi, "share": (oi / total_oi) if total_oi else None,
                   "share_pct": (100.0 * oi / total_oi) if total_oi else None}
            for side, oi in by_side.items()
        },
        "units": "OI observado em contratos; share = fração do OI conhecido (não é inventário real de dealers).",
        "partial_known_oi": unknown_oi_count > 0,
    }


def _estimated_model_result(legs, model, spot, grid, spot_index, *, rate, q,
                            session_iso, top_n, oi_shock, iv_shifts_pp,
                            time_shifts_days):
    definition = ESTIMATED_MODEL_DEFINITIONS[model]
    reference_weights = inventory.weights_for(None)
    base_panels = _prepare_estimated_panels(legs, grid, rate=rate, q=q)
    base_components = _components_from_panels(base_panels, model, len(grid))
    base_profile = _profile_from_components(base_components, grid, reference_weights)
    base_summary = _summary_at_spot(base_panels, model, spot_index, spot,
                                    reference_weights, session_iso)
    base_evaluator = _make_estimated_evaluator(
        legs, model, reference_weights, rate=rate, q=q,
        iv_shift_pp=0.0, time_offset_days=0, oi_factors=None,
    )
    base_flip = _estimated_flip_result(
        base_profile, spot, base_summary.get("gross"), base_evaluator, base_summary
    )
    removal = _estimated_removal(
        base_panels, model, spot_index, spot, reference_weights,
        session_iso, base_summary,
    )

    concentration = oi_concentration_metrics(legs)
    top_strikes = set(concentration["top_strikes"][:max(int(top_n), 1)])
    minus_factor = 1.0 - float(oi_shock)
    plus_factor = 1.0 + float(oi_shock)
    oi_minus = {idx: (minus_factor if leg["strike"] in top_strikes else 1.0)
                for idx, leg in enumerate(legs)}
    oi_plus = {idx: (plus_factor if leg["strike"] in top_strikes else 1.0)
               for idx, leg in enumerate(legs)}

    scenarios = {}
    scenarios["base"] = _slim_estimated_scenario(
        "base", base_summary, base_flip,
        iv_shift_pp=0.0, time_offset_days=0, oi_factors=None,
    )
    for shift in iv_shifts_pp:
        shift_value = float(shift)
        name = f"iv_{shift_value:+.0f}pp"
        panels = _prepare_estimated_panels(
            legs, grid, rate=rate, q=q, iv_shift_pp=shift_value,
        )
        components = _components_from_panels(panels, model, len(grid))
        summary = _summary_at_spot(panels, model, spot_index, spot,
                                   reference_weights, session_iso)
        profile = _profile_from_components(components, grid, reference_weights)
        evaluator = _make_estimated_evaluator(
            legs, model, reference_weights, rate=rate, q=q,
            iv_shift_pp=shift_value, time_offset_days=0, oi_factors=None,
        )
        flip_result = _estimated_flip_result(profile, spot, summary.get("gross"),
                                             evaluator, summary)
        scenarios[name] = _slim_estimated_scenario(
            name, summary, flip_result, iv_shift_pp=shift_value,
            time_offset_days=0, oi_factors=None,
            note=("Gamma informado fica no valor observado; o choque de IV afeta "
                  "apenas as lacunas BSM." if model == ESTIMATED_MODEL_INFORMED else
                  "Todos os contratos BSM reprecificados com IV deslocada em pontos percentuais."),
        )
    for offset in time_shifts_days:
        offset_days = int(offset)
        name = "time_after_1d" if offset_days > 0 else "time_before_1d"
        panels = _prepare_estimated_panels(
            legs, grid, rate=rate, q=q, time_offset_days=offset_days,
        )
        components = _components_from_panels(panels, model, len(grid))
        summary = _summary_at_spot(panels, model, spot_index, spot,
                                   reference_weights, session_iso)
        profile = _profile_from_components(components, grid, reference_weights)
        evaluator = _make_estimated_evaluator(
            legs, model, reference_weights, rate=rate, q=q,
            iv_shift_pp=0.0, time_offset_days=offset_days, oi_factors=None,
        )
        flip_result = _estimated_flip_result(profile, spot, summary.get("gross"),
                                             evaluator, summary)
        scenarios[name] = _slim_estimated_scenario(
            name, summary, flip_result, iv_shift_pp=0.0,
            time_offset_days=offset_days, oi_factors=None,
            note=("D+1: séries com prazo esgotado são retiradas do inventário ativo; "
                  "Gamma informado não é reavaliado pelo tempo." if offset_days > 0 else
                  "D−1: um dia adicional de prazo nos contratos ativos; Gamma informado permanece observado em D."),
        )
    for direction, factors, sign_label in (
        ("minus", oi_minus, "-"), ("plus", oi_plus, "+")
    ):
        name = f"oi_top_{direction}_{int(round(float(oi_shock) * 100))}pct"
        panels = _prepare_estimated_panels(
            legs, grid, rate=rate, q=q, oi_factors=factors,
        )
        components = _components_from_panels(panels, model, len(grid))
        summary = _summary_at_spot(panels, model, spot_index, spot,
                                   reference_weights, session_iso)
        profile = _profile_from_components(components, grid, reference_weights)
        evaluator = _make_estimated_evaluator(
            legs, model, reference_weights, rate=rate, q=q,
            iv_shift_pp=0.0, time_offset_days=0, oi_factors=factors,
        )
        flip_result = _estimated_flip_result(profile, spot, summary.get("gross"),
                                             evaluator, summary)
        scenarios[name] = _slim_estimated_scenario(
            name, summary, flip_result, iv_shift_pp=0.0,
            time_offset_days=0, oi_factors=factors,
            oi_shock=float(oi_shock) * (1.0 if direction == "plus" else -1.0),
            top_oi_strikes=sorted(top_strikes),
            note=f"OI dos {len(top_strikes)} maiores strikes por OI multiplicado por "
                 f"{1.0 + (float(oi_shock) if direction == 'plus' else -float(oi_shock)):.2f}.",
        )

    flips = [name for name, entry in scenarios.items() if entry.get("flip") is not None]
    finite_flips = [scenarios[name]["flip"] for name in flips]
    sensitivity = {
        "label": ESTIMATED_LABEL,
        "estimate": True,
        "iv_shifts_pp": [float(value) for value in iv_shifts_pp],
        "time_shifts_days": [int(value) for value in time_shifts_days],
        "oi_shock": float(oi_shock),
        "top_n_strikes": int(top_n),
        "top_oi_strikes": sorted(top_strikes),
        "scenarios": scenarios,
        "flip_dispersion": {
            "min": min(finite_flips) if finite_flips else None,
            "max": max(finite_flips) if finite_flips else None,
            "range_brl": (max(finite_flips) - min(finite_flips)) if finite_flips else None,
            "n_finite": len(finite_flips),
            "n_scenarios": len(scenarios),
            "no_root_scenarios": [name for name, entry in scenarios.items()
                                  if entry.get("flip") is None],
            "multiple_root_scenarios": [name for name, entry in scenarios.items()
                                        if len(entry.get("flips") or []) >= 2],
        },
        "note": (
            "Dispersão condicional do flip estimado sob IV ±2 p.p., tempo D±1 e "
            "concentração de OI dos maiores strikes; não é intervalo de confiança."
        ),
    }

    inventory_items = {}
    for name, definition_item in inventory.portfolios().items():
        weights = inventory.weights_for(name)
        if name == "reference":
            profile = base_profile
            summary = base_summary
            flip_result = base_flip
            evaluator = base_evaluator
        else:
            profile = _profile_from_components(base_components, grid, weights)
            summary = _summary_at_spot(base_panels, model, spot_index, spot,
                                       weights, session_iso)
            evaluator = _make_estimated_evaluator(
                legs, model, weights, rate=rate, q=q,
                iv_shift_pp=0.0, time_offset_days=0, oi_factors=None,
            )
            flip_result = _estimated_flip_result(
                profile, spot, summary.get("gross"), evaluator, summary
            )
        inventory_items[name] = {
            "name": name,
            "label": definition_item["label"],
            "scenario_label": ESTIMATED_LABEL,
            "note": definition_item["note"],
            "weights": weights,
            "estimate": True,
            "is_hypothesis": True,
            "origin": "Hipótese de inventário; não representa posição real de dealers.",
            "status": summary.get("status"),
            "flip_status": flip_result.get("status"),
            "net": summary.get("net"),
            "gross": summary.get("gross"),
            "compensation": summary.get("compensation"),
            "compensation_pct": summary.get("compensation_pct"),
            "regime": summary.get("regime"),
            "coverage": summary.get("coverage"),
            "coverage_by_count": summary.get("coverage_by_count"),
            "partial": summary.get("partial"),
            "complete": summary.get("complete"),
            "flip": flip_result.get("flip"),
            "flips": list(flip_result.get("flips") or []),
            "root_count": len(flip_result.get("flips") or []),
            "multiple_roots": len(flip_result.get("flips") or []) >= 2,
            "roots_detail": flip_result.get("roots_detail") or [],
            "elasticity": flip_result.get("elasticity"),
            "elasticity_suppressed": flip_result.get("elasticity_suppressed"),
            "reason": flip_result.get("reason"),
        }
    inventory_hypotheses = {
        "label": ESTIMATED_LABEL,
        "estimate": True,
        "is_hypothesis": True,
        "origin": "Hipóteses de inventário aplicadas ao mesmo OI/Gamma estimado; não são posição real de dealers.",
        "order": list(inventory_items),
        "hypotheses": inventory_items,
    }
    inventory_for_stability = {
        f"inventory_{name}": {
            "flip": item.get("flip"), "flips": item.get("flips"),
            "regime": item.get("regime"),
        } for name, item in inventory_items.items()
    }
    all_stability_entries = dict(scenarios)
    all_stability_entries.update(inventory_for_stability)
    stability = _stability_summary(all_stability_entries, spot)

    model_result = {
        "name": model,
        "label": ESTIMATED_LABEL,
        "scenario_label": ESTIMATED_LABEL,
        "title": definition["title"],
        "short_label": definition["short_label"],
        "estimate": True,
        "is_estimate": True,
        "origin": ESTIMATED_ORIGIN,
        "method": definition["method"],
        "assumptions": definition["assumptions"],
        "spot": float(spot),
        "rate": float(rate),
        "q": float(q),
        "units": "GEX em R$ por movimento de 1% do spot; bruto = soma dos módulos antes de agregar por strike",
        "net": base_summary.get("net"),
        "gross": base_summary.get("gross"),
        "compensation": base_summary.get("compensation"),
        "compensation_pct": base_summary.get("compensation_pct"),
        "regime": base_summary.get("regime"),
        "regime_is_estimated": True,
        "partial": base_summary.get("partial"),
        "complete": base_summary.get("complete"),
        "status": base_summary.get("status"),
        "coverage": base_summary.get("coverage"),
        "coverage_by_count": base_summary.get("coverage_by_count"),
        "covered_oi": base_summary.get("covered_oi"),
        "known_oi": base_summary.get("known_oi"),
        "missing_oi": base_summary.get("missing_oi"),
        "missing_legs": base_summary.get("missing_legs"),
        "unknown_oi_count": base_summary.get("unknown_oi_count"),
        "informed_legs": base_summary.get("informed_legs"),
        "bsm_legs": base_summary.get("bsm_legs"),
        "zero_oi_legs": base_summary.get("zero_oi_legs"),
        "informed_oi": base_summary.get("informed_oi"),
        "bsm_oi": base_summary.get("bsm_oi"),
        "walls": base_summary.get("walls"),
        "walls_partial": base_summary.get("walls_partial"),
        "per_expiry": base_summary.get("per_expiry"),
        "dte_buckets": base_summary.get("dte_buckets"),
        "gross_gex_per_day": base_summary.get("gross_gex_per_day"),
        "gross_gex_per_day_positive_tenor_only": True,
        "flip": base_flip.get("flip"),
        "flips": list(base_flip.get("flips") or []),
        "flip_stability": base_flip,
        "flip_status": base_flip.get("status"),
        "flip_unavailable_reason": base_flip.get("reason"),
        "removal": removal,
        "sensitivity": sensitivity,
        "inventory_hypotheses": inventory_hypotheses,
        "inventory_is_hypothesis": True,
        "stability": stability,
        "notes": [
            "Estimado parcial com cobertura explícita; não é total observado.",
            "Sem zero imputado: ausências de OI/IV/Gamma permanecem nulas.",
            "Hipóteses de inventário não são posição real de dealers.",
            "Raízes múltiplas preservadas; flip destacado é a raiz mais próxima (desempate pelo menor valor).",
        ],
    }
    return model_result


def build_estimated_scenarios(surface_or_records, spot, *, session_iso=None,
                              rate=None, q=0.0, top_n=3, oi_shock=0.20,
                              iv_shifts_pp=(-2.0, 2.0), time_shifts_days=(-1, 1),
                              observed_regime=None, observed_flip=None):
    """Compensação, retirada, flip e sensibilidade estimados separados.

    Usa os registros de ``bova11_iv_surface.build_iv_surface`` (IV decimal e
    Gamma informado por lado) e mantém dois modelos explícitos:
    ``informed_bsm_gaps`` (Gamma informado prioritário + lacunas BSM) e
    ``bsm_uniform`` (BSM uniforme q=0). Parcial é sempre rotulado
    ``Estimado`` com cobertura; ausências não viram zero e inventário é
    hipótese, nunca posição observada.
    """
    import bova11_tex_dex_vex as tex

    rate_value = tex.DEFAULT_RATE if rate is None else float(rate)
    spot_value = _finite(spot)
    if spot_value is None or spot_value <= 0:
        return {
            "available": False, "label": ESTIMATED_LABEL, "estimate": True,
            "reason": "Spot inválido para cenário estimado.", "models": {},
            "agreement": None, "notes": [ESTIMATED_ORIGIN],
        }
    collected = collect_estimated_legs(surface_or_records, spot_value,
                                       session_iso=session_iso)
    legs = collected["legs"]
    session = session_iso or collected.get("surface_session")
    if not legs:
        return {
            "available": False, "label": ESTIMATED_LABEL, "estimate": True,
            "reason": "Sem contratos válidos para cenário estimado.",
            "models": {}, "agreement": None,
            "expired_expiries": collected.get("expired_expiries", []),
            "notes": [ESTIMATED_ORIGIN],
        }
    grid, spot_index = _estimated_grid(legs, spot_value)
    concentration = oi_concentration_metrics(legs)
    models = {}
    for model in ESTIMATED_MODEL_ORDER:
        models[model] = _estimated_model_result(
            legs, model, spot_value, grid, spot_index, rate=rate_value,
            q=float(q or 0.0), session_iso=session, top_n=top_n,
            oi_shock=oi_shock, iv_shifts_pp=iv_shifts_pp,
            time_shifts_days=time_shifts_days,
        )
    agreement = _compare_estimated_models(models, spot_value)
    observed_available = observed_regime in ("Long Gamma", "Short Gamma", "Neutro") or observed_flip is not None
    observed_comparison = {
        "available": observed_available,
        "observed_regime": observed_regime,
        "observed_flip": observed_flip,
        "reason": None if observed_available else "Totais/flip observados indisponíveis (cobertura parcial).",
    }
    if observed_available:
        observed_comparison["estimated_regimes"] = {name: model["regime"] for name, model in models.items()}
        observed_comparison["estimated_flips"] = {name: model["flip"] for name, model in models.items()}
        observed_comparison["regime_matches"] = {
            name: (model["regime"] == observed_regime if observed_regime else None)
            for name, model in models.items()
        }
        observed_comparison["flip_matches"] = {
            name: (abs(model["flip"] - observed_flip) <= (max(0.01, abs(spot_value) * FLIP_AGREEMENT_TOLERANCE_RATIO))
                   if model["flip"] is not None and observed_flip is not None else None)
            for name, model in models.items()
        }
    return {
        "available": True,
        "label": ESTIMATED_LABEL,
        "scenario_label": ESTIMATED_LABEL,
        "estimate": True,
        "is_estimate": True,
        "origin": ESTIMATED_ORIGIN,
        "spot": spot_value,
        "session_iso": session,
        "rate": rate_value,
        "q": float(q or 0.0),
        "units": "GEX em R$ por movimento de 1% do spot; bruto antes do strike; hipótese call+/put−",
        "model_order": list(ESTIMATED_MODEL_ORDER),
        "models": models,
        "agreement": agreement,
        "observed_comparison": observed_comparison,
        "oi_concentration": concentration,
        "surface_coverage": collected.get("surface_coverage"),
        "surface_session": collected.get("surface_session"),
        "expired_expiries": collected.get("expired_expiries", []),
        "invalid_records": collected.get("invalid_records", 0),
        "notes": [
            ESTIMATED_ORIGIN,
            "Cenário parcial é exibido explicitamente como Estimado com cobertura por OI.",
            "Sem zero imputado: OI, IV ou Gamma ausentes ficam nulos e reduzem a cobertura.",
            "Inversão de regime é indeterminada quando falta regime base ou remanescente.",
            "Inventário é hipótese de lado; não representa posição real de dealers.",
        ],
    }


# ---------------------------------------------------------------------------
# Simulador de hedge incremental
# ---------------------------------------------------------------------------

def trading_day_dates(session_iso, horizons=HEDGE_HORIZONS):
    """Datas D+n pregões (calendário B3 compartilhado)."""
    base = date.fromisoformat(session_iso)
    output = {}
    current = base
    max_days = max(horizons)
    business = 0
    output[0] = base.isoformat()
    while business < max_days:
        current += timedelta(days=1)
        if is_b3_business_day(current):
            business += 1
            if business in horizons:
                output[business] = current.isoformat()
    for horizon in horizons:
        output.setdefault(horizon, (base + timedelta(days=horizon)).isoformat())
    return output


def build_hedge_simulator(per_exp_rows, tag, spot, *, session_iso=None, rate=None,
                          weights=None, horizons=HEDGE_HORIZONS,
                          spot_shifts=HEDGE_SPOT_SHIFTS, iv_shifts_pp=HEDGE_IV_SHIFTS_PP,
                          expiry_dates=None):
    """Reprecifica o inventário congelado em choques de spot, IV e tempo.

    O hedge incremental é ``−(DEX final em cotas − DEX inicial em cotas)`` e,
    em reais, ``hedge cotas × spot simulado``. Gamma, Vanna e Charm não são
    somados novamente: o DEX final já vem de Black-Scholes/Merton reprecificado.
    Exercício antecipado e rolagem não são simulados.
    """
    import bova11_tex_dex_vex as tex

    rate = tex.DEFAULT_RATE if rate is None else rate
    weights = inventory.weights_for(weights)
    spot = float(spot)
    if session_iso is None:
        session_iso = tex.tag_session_iso(tag)
    if not session_iso:
        return {"available": False, "reason": "Data de sessão indisponível para o simulador de hedge."}
    horizon_dates = trading_day_dates(session_iso, horizons)
    contracts = []
    warnings = []
    gaps = []
    for label, rows in per_exp_rows.items():
        if not rows:
            gaps.append(f"{label}: cadeia ausente.")
            continue
        expiry_iso = (expiry_dates or {}).get(label) or expiry_label_to_iso_nearest(label, session_iso)
        if not expiry_iso:
            gaps.append(f"{label}: vencimento não resolvido.")
            continue
        ctx = tex.resolve_pricing_context(rows, label, tag, spot, rate=rate, session_iso=session_iso)
        q = ctx.get("q") or 0.0
        for row in rows:
            strike = _finite(row.get("strike"))
            if strike is None:
                continue
            for side in ("call", "put"):
                oi = _finite(_row_side(row, side, "oi"))
                iv = _finite(_row_side(row, side, "iv"))
                if oi is None or oi < 0:
                    gaps.append(f"{label} {side} K{strike}: OI desconhecido.")
                    continue
                if oi <= 0:
                    continue
                if iv is None or iv <= 0:
                    warnings.append(f"{label} {side} K{strike}: IV ausente para OI positivo.")
                    contracts.append({
                        "expiry": label, "expiry_iso": expiry_iso, "strike": strike,
                        "side": side, "oi": oi, "iv": None, "q": q,
                    })
                    continue
                contracts.append({
                    "expiry": label, "expiry_iso": expiry_iso, "strike": strike,
                    "side": side, "oi": oi, "iv": iv, "q": q,
                })
    if not contracts:
        return {"available": False, "reason": "Sem contratos com OI positivo para o simulador de hedge.",
                "warnings": warnings}

    def reprice(horizon_iso, spot_sim, iv_shift):
        total = 0.0
        complete = not gaps
        active = 0
        dropped = set()
        reasons = list(gaps)
        for contract in contracts:
            expiry = date.fromisoformat(contract["expiry_iso"])
            horizon_date = date.fromisoformat(horizon_iso)
            dte = (expiry - horizon_date).days
            if dte <= 0:
                dropped.add(contract["expiry"])
                continue
            active += 1
            if contract["iv"] is None:
                complete = False
                reasons.append(f"{contract['expiry']} {contract['side']} K{contract['strike']}: IV ausente")
                continue
            sigma = contract["iv"] / 100.0 + iv_shift / 100.0
            if sigma <= 0:
                complete = False
                reasons.append(f"{contract['expiry']} {contract['side']} K{contract['strike']}: IV simulada não positiva")
                continue
            delta = bs_delta(spot_sim, contract["strike"], sigma, dte / 365.0,
                             contract["side"], rate, contract["q"])
            if delta is None:
                complete = False
                reasons.append(f"{contract['expiry']} {contract['side']} K{contract['strike']}: delta indisponível")
                continue
            weight = weights.get(contract["side"])
            if weight is None:
                complete = False
                reasons.append("peso de lado ausente")
                continue
            total += float(weight) * delta * contract["oi"]
        return {"dex_cotas": total if complete else None, "complete": complete,
                "active_contracts": active, "dropped_expiries": sorted(dropped),
                "reasons": reasons[:8]}

    initial = reprice(horizon_dates[0], spot, 0.0)
    initial_dex = initial["dex_cotas"]
    cells = []
    for horizon in horizons:
        horizon_iso = horizon_dates[horizon]
        for iv_shift in iv_shifts_pp:
            for spot_shift in spot_shifts:
                spot_sim = spot * (1.0 + float(spot_shift))
                final = reprice(horizon_iso, spot_sim, float(iv_shift))
                complete = final["complete"] and initial["complete"]
                hedge_cotas = None
                hedge_brl = None
                if complete and final["dex_cotas"] is not None and initial_dex is not None:
                    hedge_cotas = -(final["dex_cotas"] - initial_dex)
                    hedge_brl = hedge_cotas * spot_sim
                cells.append({
                    "horizon_days": int(horizon),
                    "horizon_date": horizon_iso,
                    "iv_shift_pp": float(iv_shift),
                    "spot_shift_pct": round(float(spot_shift) * 100.0, 4),
                    "spot_sim": spot_sim,
                    "dex_final_cotas": final["dex_cotas"] if complete else None,
                    "hedge_cotas": hedge_cotas,
                    "hedge_brl": hedge_brl,
                    "complete": complete,
                    "active_contracts": final["active_contracts"],
                    "dropped_expiries": final["dropped_expiries"],
                    "reasons": (initial["reasons"] + final["reasons"])[:8] if not complete else [],
                })
    return {
        "available": True,
        "session_iso": session_iso,
        "horizon_dates": horizon_dates,
        "spot": spot,
        "spot_shifts_pct": [round(float(v) * 100.0, 4) for v in spot_shifts],
        "iv_shifts_pp": [float(v) for v in iv_shifts_pp],
        "horizons_days": [int(v) for v in horizons],
        "weights": weights,
        "initial": {"dex_cotas": initial_dex, "complete": initial["complete"],
                    "reasons": initial["reasons"], "active_contracts": initial["active_contracts"]},
        "cells": cells,
        "warnings": warnings,
        "notes": [
            "Inventário congelado no dia D; séries são retiradas após o vencimento.",
            "Exercício antecipado e rolagem não são simulados.",
            "Hedge incremental em cotas = −(DEX final − DEX inicial); em R$ = cotas × spot simulado.",
            "DEX final é reprecificado diretamente; Gamma, Vanna e Charm não são somados novamente.",
            "Horizontes conforme o calendário B3 do projeto.",
        ],
        "units": {"hedge_cotas": "cotas do ativo", "hedge_brl": "R$", "dex_final": "cotas"},
    }
