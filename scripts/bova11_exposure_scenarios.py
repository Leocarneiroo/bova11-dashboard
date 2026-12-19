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
    return {base_regime, remaining_regime} == {"Long Gamma", "Short Gamma"}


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
