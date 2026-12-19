"""
BOVA11 — Max Pain Relevance Indicator (Multi-Expiration)
=========================================================
Lê dados de opções no formato B3, calcula max pain, GEX sintético,
concentração de OI e gera um dashboard HTML para cada vencimento.

Dependência: pandas
"""

from __future__ import annotations

from bova11_shared import parse_br_number, parse_b3_close_csv, tag_to_iso
from bova11_position_changes import (
    aggregate_walls, build_oi_surprises, history_oi_changes, liquidity_summary,
    load_wall_history, pin_risk, wall_persistence,
)
from bova11_expiry_family import (
    finite_number, deduplicate_option_rows, raw_exposures_by_strike,
    weighted_atm_iv, week_from_label, expiration_inventory,
)

import json
import math
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import pandas as pd

try:
    from .bova11_expiry_family import collapse_option_rows_by_strike, filter_expiry_family
except ImportError:
    from bova11_expiry_family import collapse_option_rows_by_strike, filter_expiry_family


# ─────────────────────────────────────────────────────────────
# 1.  PARSER – formato B3
# ─────────────────────────────────────────────────────────────

def _parse_br_number(raw):
    return finite_number(parse_br_number(raw, none_on_blank=True))


def load_b3_options(path: str | Path, *, ref_date=None) -> pd.DataFrame:
    """
    Lê CSV de opções B3 (fechamento) e retorna DataFrame normalizado com
    colunas: strike, call_oi, put_oi, call_delta, put_delta,
             call_gamma, put_gamma, call_iv, put_iv,
             call_last, put_last, call_bid, call_ask, put_bid, put_ask,
             call_trades, put_trades, call_ticker, put_ticker.
    """
    rows = parse_b3_close_csv(str(path), ref_date=ref_date)
    return pd.DataFrame(rows)


def load_b3_volume(path: str | Path) -> pd.DataFrame:
    """Lê CSV de volume B3 e retorna DataFrame com strike, call_vol, put_vol."""
    p = Path(path)
    if not p.is_file():
        return pd.DataFrame(columns=["call_ticker", "put_ticker", "strike", "call_vol", "put_vol", "call_oi_v", "put_oi_v"])
    raw = p.read_bytes().decode("latin-1")
    lines = [l.strip() for l in raw.splitlines() if l.strip()]

    rows = []
    for line in lines[1:]:
        cols = line.split(";")
        if len(cols) < 10:
            continue
        strike = _parse_br_number(cols[5]) if len(cols) > 5 else 0
        if strike == 0:
            continue
        rows.append({
            "call_ticker": cols[0].strip(),
            "put_ticker": cols[10].strip() if len(cols) > 10 else "",
            "strike":   strike,
            "call_vol": _parse_br_number(cols[1]),
            "put_vol":  _parse_br_number(cols[9]) if len(cols) > 9 else 0,
            "call_oi_v": _parse_br_number(cols[2]),
            "put_oi_v":  _parse_br_number(cols[8]) if len(cols) > 8 else 0,
        })
    df = pd.DataFrame(rows)
    if df.empty or "strike" not in df.columns:
        return pd.DataFrame(columns=["call_ticker", "put_ticker", "strike", "call_vol", "put_vol", "call_oi_v", "put_oi_v"])
    # Filter out rows with zero strike (stale W4 entries in monthly files)
    df = df[df["strike"] > 0]
    return df


# ─────────────────────────────────────────────────────────────
# 2.  MAX PAIN
# ─────────────────────────────────────────────────────────────

def calc_max_pain(df: pd.DataFrame) -> tuple[pd.DataFrame, float, float]:
    """
    Calcula max pain a partir de OI e strikes.
    Retorna (DataFrame com curva, strike do max pain, perda mínima).
    """
    df = collapse_option_rows_by_strike(df)
    if df.empty or df[["call_oi", "put_oi"]].isna().any().any():
        return pd.DataFrame(columns=["strike", "call_loss", "put_loss", "total_loss"]), None, None
    strikes = sorted(df["strike"].unique())
    results = []

    for exp_strike in strikes:
        call_loss = 0.0
        put_loss = 0.0
        for _, row in df.iterrows():
            s = row["strike"]
            # Se expira em exp_strike, quanto cada opção perde?
            if s < exp_strike:
                call_loss += (exp_strike - s) * row["call_oi"]
            if s > exp_strike:
                put_loss += (s - exp_strike) * row["put_oi"]
        results.append({
            "strike": exp_strike,
            "call_loss": call_loss,
            "put_loss": put_loss,
            "total_loss": call_loss + put_loss,
        })

    curve = pd.DataFrame(results)
    idx = curve["total_loss"].idxmin()
    return curve, float(curve.loc[idx, "strike"]), float(curve.loc[idx, "total_loss"])


# ─────────────────────────────────────────────────────────────
# 3.  GEX SINTÉTICO (a partir dos Greeks)
# ─────────────────────────────────────────────────────────────

def calc_gex(df: pd.DataFrame, spot: float) -> pd.DataFrame:
    """
    Calcula Gamma Exposure por strike.
    GEX_call = Gamma × OI × Spot² × 0.01  (positivo)
    GEX_put  = Gamma × OI × Spot² × 0.01  (negativo – dealers short puts)
    """
    return raw_exposures_by_strike(df, spot)


# ─────────────────────────────────────────────────────────────
# 4.  SCORING ENGINE  (mesmo do SPY, adaptado)
# ─────────────────────────────────────────────────────────────

@dataclass
class CriterionResult:
    name: str
    label: str
    score: int
    max_score: int = 10
    detail: str = ""
    raw_value: float = 0.0

    @property
    def pct(self) -> float:
        return (self.score / self.max_score) * 100 if self.max_score else 0


@dataclass
class ExpirationAnalysis:
    label: str
    exp_date: str
    exp_type: str          # "Semanal" / "Mensal"
    dte: int
    max_pain: float
    spot: float
    criteria: list[CriterionResult] = field(default_factory=list)
    mp_curve: list[dict] = field(default_factory=list)
    gex_data: list[dict] = field(default_factory=list)
    top_call_oi: list[dict] = field(default_factory=list)
    top_put_oi: list[dict] = field(default_factory=list)
    total_call_oi: float = 0
    total_put_oi: float = 0
    total_call_vol: float = 0
    total_put_vol: float = 0
    net_gex: float = 0
    exposure_coverage: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    walls: dict = field(default_factory=dict)
    pin_risk: dict = field(default_factory=dict)
    liquidity: dict = field(default_factory=dict)
    wall_persistence: dict = field(default_factory=dict)
    oi_surprise: dict = field(default_factory=dict)

    @property
    def total_score(self) -> int:
        return sum(c.score for c in self.criteria)

    @property
    def max_possible(self) -> int:
        return sum(c.max_score for c in self.criteria)

    @property
    def pct_score(self) -> float:
        return (self.total_score / self.max_possible) * 100 if self.max_possible else 0

    @property
    def distance_pct(self) -> float:
        return (self.max_pain - self.spot) / self.spot * 100 if self.max_pain is not None else None

    @property
    def direction(self) -> str:
        if self.max_pain is None:
            return "N/A"
        if self.max_pain > self.spot:
            return "para cima"
        elif self.max_pain < self.spot:
            return "para baixo"
        return "neutro"

    @property
    def verdict(self) -> str:
        if self.max_pain is None:
            return "N/A"
        p = self.pct_score
        if p >= 75:   return "Sinais fortes"
        if p >= 55:   return "Sinais moderados"
        if p >= 40:   return "Sinais fracos"
        return "Sinais mínimos"

    @property
    def verdict_color(self) -> str:
        p = self.pct_score
        if p >= 75:   return "#1D9E75"
        if p >= 55:   return "#6B9E1D"
        if p >= 40:   return "#D4870E"
        return "#C9403B"


def score_distance(spot: float, mp: float) -> CriterionResult:
    pct = abs(spot - mp) / spot * 100
    thresholds = [(0.5, 10), (1.0, 8), (2.0, 6), (3.0, 4), (5.0, 2)]
    s = 0
    for t, v in thresholds:
        if pct <= t:
            s = v
            break
    interp = "muito próximo" if pct <= 0.5 else "próximo" if pct <= 1.5 else "distante"
    return CriterionResult("distance", "Distância spot → max pain",
                           s, detail=f"{pct:.2f}%", raw_value=pct)


def score_dte(dte: int) -> CriterionResult:
    mapping = [(0, 10), (1, 9), (2, 8), (3, 7), (5, 5), (10, 3)]
    s = 2
    for t, v in mapping:
        if dte <= t:
            s = v
            break
    return CriterionResult("dte", "Dias até expiração (DTE)",
                           s, detail=f"{dte} DTE", raw_value=float(dte))


def score_curvature(curve_df: pd.DataFrame, mp_strike: float, mp_loss: float) -> CriterionResult:
    offsets = [1, 2, 3]
    losses = []
    for off in offsets:
        above = curve_df[curve_df["strike"] == mp_strike + off]
        below = curve_df[curve_df["strike"] == mp_strike - off]
        if not above.empty and not below.empty:
            losses.append((above["total_loss"].values[0] + below["total_loss"].values[0]) / 2)
    if losses and mp_loss > 0:
        curv = ((sum(losses) / len(losses)) - mp_loss) / mp_loss * 100
    else:
        curv = 0
    thresholds = [(20, 10), (10, 8), (5, 6), (2, 4)]
    s = 2
    for t, v in thresholds:
        if curv >= t:
            s = v
            break
    return CriterionResult("curvature", "Curvatura do vale",
                           s, detail=f"{curv:.1f}%", raw_value=curv)


def score_gex(net_gex: float) -> CriterionResult:
    if finite_number(net_gex) is None:
        return CriterionResult("gex", "Gamma Exposure", 0, max_score=0, detail="N/A", raw_value=None)
    if net_gex > 50_000:      s = 10
    elif net_gex > 10_000:    s = 8
    elif net_gex > 0:         s = 6
    elif net_gex > -10_000:   s = 4
    else:                     s = 2
    regime = "Positivo — estabilização" if net_gex > 0 else "Negativo — desestabilização"
    return CriterionResult("gex", "Regime de GEX",
                           s, detail=regime, raw_value=net_gex)


def score_oi_concentration(df: pd.DataFrame, mp_strike: float, band: float = 2.0) -> CriterionResult:
    total = df["call_oi"].sum() + df["put_oi"].sum()
    near = df[(df["strike"] >= mp_strike - band) & (df["strike"] <= mp_strike + band)]
    near_oi = near["call_oi"].sum() + near["put_oi"].sum()
    pct = (near_oi / total * 100) if total > 0 else 0
    thresholds = [(30, 10), (20, 8), (15, 6), (10, 4)]
    s = 2
    for t, v in thresholds:
        if pct >= t:
            s = v
            break
    return CriterionResult("oi_conc", "Concentração de OI no max pain",
                           s, detail=f"{pct:.1f}%", raw_value=pct)


def score_pcr(call_oi: float, put_oi: float) -> CriterionResult:
    if call_oi is None or put_oi is None or call_oi == 0:
        detail = "Somente puts" if call_oi == 0 and put_oi is not None and put_oi > 0 else "N/A"
        return CriterionResult("pcr", "Put/Call Ratio (OI)", 0, max_score=0, detail=detail, raw_value=None)
    pcr = put_oi / call_oi
    if 0.7 <= pcr <= 1.3:    s = 8
    elif 0.5 <= pcr <= 1.5:  s = 6
    else:                    s = 3
    interp = "equilibrado" if 0.7 <= pcr <= 1.3 else "desequilibrado"
    return CriterionResult("pcr", "Put/Call Ratio (OI)",
                           s, detail=f"{pcr:.2f}", raw_value=pcr)


def score_volume_activity(call_vol: float, put_vol: float, call_oi: float, put_oi: float) -> CriterionResult:
    """Volume total relativo ao OI — mede atividade de hedge."""
    if any(finite_number(value) is None for value in (call_vol, put_vol, call_oi, put_oi)):
        return CriterionResult("vol_activity", "Atividade de volume vs OI", 0, max_score=0, detail="N/A", raw_value=None)
    total_vol = call_vol + put_vol
    total_oi = call_oi + put_oi
    ratio = total_vol / total_oi if total_oi > 0 else 0
    if ratio >= 0.5:    s = 9
    elif ratio >= 0.3:  s = 7
    elif ratio >= 0.1:  s = 5
    elif ratio >= 0.05: s = 3
    else:               s = 1
    return CriterionResult("vol_activity", "Atividade de volume vs OI",
                           s, detail=f"{ratio:.2%}", raw_value=ratio)


# ─────────────────────────────────────────────────────────────
# 5.  ORCHESTRATOR
# ─────────────────────────────────────────────────────────────

VENC_DATES = {
    "27 mar w4":     "2026-03-27",
    "2 abr w1":      "2026-04-02",
    "10 abr w2":     "2026-04-10",
    "17 abr mensal": "2026-04-17",
    "24 abr w2":     "2026-04-24",
    "30 abr w5":     "2026-04-30",
    "15 mai mensal": "2026-05-15",
}

_MESES_PT = {"jan":"Jan","fev":"Fev","mar":"Mar","abr":"Abr","mai":"Mai","jun":"Jun",
             "jul":"Jul","ago":"Ago","set":"Set","out":"Out","nov":"Nov","dez":"Dez"}

def _fmt_label(raw: str) -> str:
    parts = raw.strip().split()
    out = []
    for p in parts:
        lp = p.lower()
        if lp in _MESES_PT:                            out.append(_MESES_PT[lp])
        elif lp.startswith("w") and lp[1:].isdigit():  out.append("— " + p.upper())
        elif lp == "mensal":                            out.append("— Mensal")
        else:                                           out.append(p.capitalize())
    return " ".join(out)

def _resolve_exp_date(label_raw: str, ref: Optional[date] = None) -> str:
    from bova11_shared import expiry_label_to_iso_nearest
    return expiry_label_to_iso_nearest(label_raw, ref or date.today()) or ""


def _discover_expirations(data_dir: Path, ref_tag: str, ref: Optional[date] = None) -> list:
    """Inventário comum: fechamentos do dia + vencimentos ativos da sessão anterior."""
    reference = ref.isoformat() if ref else tag_to_iso(ref_tag)
    if not reference:
        return []
    result = []
    for entry in expiration_inventory(Path(data_dir).resolve(), ref_tag, reference):
        label_raw = str(entry.get("label") or "").replace("_", " ").strip()
        if not label_raw:
            continue
        week = week_from_label(label_raw)
        result.append({
            "label": _fmt_label(label_raw),
            "raw_label": label_raw,
            "exp_date": entry.get("exp_date") or "",
            "exp_type": f"Semanal {week}" if week else "Mensal",
            "file": entry.get("close"),
            "vol_file": entry.get("volume"),
        })
    result.sort(key=lambda item: (item["exp_date"] or "9999-99-99", item["label"]))
    return result


def infer_spot(df: pd.DataFrame) -> float:
    """Infere o spot a partir do delta ATM (delta_call ≈ 0.50)."""
    if df.empty:
        return 0.0
    df_grouped = df.groupby("strike", as_index=False).agg({"call_delta": "mean"})
    best = df_grouped.iloc[(df_grouped["call_delta"] - 0.50).abs().argsort()[:1]]
    return float(best["strike"].values[0])


def analyze_expiration(data_dir: Path, exp_cfg: dict, ref_date: date, spot: float = None) -> Optional[ExpirationAnalysis]:
    """Análise completa de uma expiração. Se spot=None, infere do delta ATM."""
    file_ref = exp_cfg.get("file")
    if not file_ref:
        return None
    file_path = Path(file_ref)
    if not file_path.is_absolute():
        file_path = data_dir / file_path
    if not file_path.is_file():
        return None
    df_raw = load_b3_options(file_path, ref_date=ref_date.isoformat())
    if df_raw.empty:
        return None
    df_raw = filter_expiry_family(df_raw, exp_cfg["exp_date"], exp_cfg["exp_type"])
    if df_raw.empty:
        return None
    df = collapse_option_rows_by_strike(df_raw)

    vol_ref = exp_cfg.get("vol_file")
    vol_path = None
    if vol_ref:
        vol_path = Path(vol_ref)
        if not vol_path.is_absolute():
            vol_path = data_dir / vol_path
    vol_df = load_b3_volume(vol_path) if vol_path is not None else pd.DataFrame(
        columns=["call_ticker", "put_ticker", "strike", "call_vol", "put_vol", "call_oi_v", "put_oi_v"])
    if not vol_df.empty:
        vol_df = filter_expiry_family(vol_df, exp_cfg["exp_date"], exp_cfg["exp_type"])
        vol_df = collapse_option_rows_by_strike(vol_df)

    # Merge volume
    if not vol_df.empty:
        strikes_in_df = set(df["strike"].values)
        vol_df = vol_df[vol_df["strike"].isin(strikes_in_df)]
        df = df.merge(vol_df[["strike", "call_vol", "put_vol"]],
                      on="strike", how="left")
    else:
        df["call_vol"] = float("nan")
        df["put_vol"] = float("nan")

    # Garante sequência crescente de strike para charts/tabelas
    df = df[df["strike"] > 0].sort_values("strike").reset_index(drop=True)

    if spot is None:
        spot = infer_spot(df)
    dte = 0
    if exp_cfg["exp_date"]:
        exp_date = datetime.strptime(exp_cfg["exp_date"], "%Y-%m-%d").date()
        dte = max((exp_date - ref_date).days, 0)

    # Max Pain
    curve, mp_strike, mp_loss = calc_max_pain(df)

    # GEX
    gex_df = calc_gex(df_raw, spot)
    net_gex = float(gex_df["net_gex"].sum()) if gex_df["net_gex"].notna().all() else None

    # OI totals
    total_call_oi = df["call_oi"].sum() if df["call_oi"].notna().all() else None
    total_put_oi = df["put_oi"].sum() if df["put_oi"].notna().all() else None
    total_call_vol = df["call_vol"].sum() if df["call_vol"].notna().all() else None
    total_put_vol = df["put_vol"].sum() if df["put_vol"].notna().all() else None

    # Top OI
    top_calls = (
        df.nlargest(5, "call_oi")[["strike", "call_oi"]]
        .rename(columns={"call_oi": "oi"})
        .to_dict("records")
    )
    top_puts = (
        df.nlargest(5, "put_oi")[["strike", "put_oi"]]
        .rename(columns={"put_oi": "oi"})
        .to_dict("records")
    )

    # Scoring
    criteria = [
        score_distance(spot, mp_strike) if mp_strike is not None else CriterionResult("distance", "Distância", 0, max_score=0, detail="N/A", raw_value=None),
        score_dte(dte),
        score_curvature(curve, mp_strike, mp_loss) if mp_strike is not None else CriterionResult("curvature", "Curvatura", 0, max_score=0, detail="N/A", raw_value=None),
        score_gex(net_gex),
        score_oi_concentration(df, mp_strike) if total_call_oi is not None and total_put_oi is not None else CriterionResult("oi", "Concentração OI", 0, max_score=0, detail="N/A", raw_value=None),
        score_pcr(total_call_oi, total_put_oi),
        score_volume_activity(total_call_vol, total_put_vol,
                              total_call_oi, total_put_oi) if total_call_oi is not None and total_put_oi is not None else CriterionResult("vol_activity", "Atividade", 0, max_score=0, detail="N/A", raw_value=None),
    ]

    # Prepare chart data
    mp_curve_data = curve.to_dict("records")
    gex_chart = gex_df[["strike", "call_gex", "put_gex", "net_gex"]].astype(object).where(gex_df.notna(), None).to_dict("records")

    position_rows = [dict(row, expiry_date=exp_cfg["exp_date"]) for row in df.to_dict("records")]
    walls = aggregate_walls(position_rows, spot=spot, session_date=ref_date.isoformat())
    pin = pin_risk(position_rows, spot=spot, session_date=ref_date.isoformat())
    liquidity = liquidity_summary(position_rows, session_date=ref_date.isoformat())["summary"]
    history_prev = load_wall_history(
        data_dir, exp_cfg.get("raw_label") or exp_cfg["label"], ref_date.isoformat(), spot=spot,
        exp_date=exp_cfg.get("exp_date"), exp_type=exp_cfg.get("exp_type"), max_sessions=20,
    )
    current_snapshot = {"date": ref_date.isoformat(), "spot": spot, "records": position_rows}
    full_history = history_prev + [current_snapshot]
    persist = {
        f"{side}_{kind}": wall_persistence(full_history, side=side, wall_type=kind)
        for side in ("call", "put") for kind in ("oi", "exposure")
    }
    history_changes = history_oi_changes(full_history)
    current_changes = history_changes.get(ref_date.isoformat(), [])
    prior_changes = {d: rows for d, rows in history_changes.items() if d < ref_date.isoformat()}
    surprises = build_oi_surprises(
        current_changes, prior_changes, forward=spot, session_date=ref_date.isoformat(),
    )
    valid_surprises = [item for item in surprises if item.get("status") == "ok"]
    surprise_summary = {
        "available": len(valid_surprises), "total": len(surprises),
        "status": "ok" if valid_surprises else "N/D",
        "top": sorted(valid_surprises, key=lambda item: abs(item.get("score") or 0.0), reverse=True)[:3],
    }
    return ExpirationAnalysis(
        label=exp_cfg["label"],
        exp_date=exp_cfg["exp_date"],
        exp_type=exp_cfg["exp_type"],
        dte=dte,
        max_pain=mp_strike,
        spot=spot,
        criteria=criteria,
        mp_curve=mp_curve_data,
        gex_data=gex_chart,
        top_call_oi=top_calls,
        top_put_oi=top_puts,
        total_call_oi=total_call_oi,
        total_put_oi=total_put_oi,
        total_call_vol=total_call_vol,
        total_put_vol=total_put_vol,
        net_gex=net_gex,
        exposure_coverage=dict(gex_df.attrs),
        walls=walls,
        pin_risk=pin,
        liquidity=liquidity,
        wall_persistence=persist,
        oi_surprise=surprise_summary,
    )



def _fmt_k(v: float) -> str:
    if finite_number(v) is None:
        return "N/A"
    if abs(v) >= 1_000_000:
        return f"{v/1_000_000:.1f}M"
    if abs(v) >= 1_000:
        return f"{v/1_000:.0f}k"
    return f"{v:.0f}"


def _fmt_date_br(iso: str) -> str:
    try:
        return datetime.strptime(iso, "%Y-%m-%d").strftime("%d/%m/%Y")
    except Exception:
        return "N/A"


def _fmt_oi_total(a: ExpirationAnalysis) -> str:
    if a.total_call_oi is None or a.total_put_oi is None:
        return "N/A"
    return _fmt_k(a.total_call_oi + a.total_put_oi)


def _fmt_pos(value, digits=2):
    number = finite_number(value)
    if number is None:
        return "N/D"
    return f"{number:,.{digits}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_pos_pct(value, digits=1):
    number = finite_number(value)
    if number is None:
        return "N/D"
    return f"{number * 100:.{digits}f}%".replace(".", ",")


def _position_section_html(a: ExpirationAnalysis) -> str:
    walls = a.walls or {}
    pin = a.pin_risk or {}
    liq = a.liquidity or {}
    if not walls and not pin and not liq:
        return ""
    by_side = walls.get("by_side") or {}
    def wall_line(side, kind):
        wall = (by_side.get(side) or {}).get(f"by_{kind}")
        if not wall:
            return "N/D"
        strike = _fmt_pos(wall.get("strike"), 2)
        if kind == "oi":
            return f"K{strike} · OI {_fmt_k(wall.get('value'))} · {_fmt_pos(wall.get('distance_pct'), 2)}% do spot"
        return f"K{strike} · {_fmt_pos(wall.get('value'), 0)}/1% · {_fmt_pos(wall.get('distance_pct'), 2)}% do spot"
    band = "N/D"
    if finite_number(pin.get("band_lower")) is not None and finite_number(pin.get("band_upper")) is not None:
        band = f"R$ {_fmt_pos(pin.get('band_lower'), 2)}–{_fmt_pos(pin.get('band_upper'), 2)}"
    status = pin.get("status_label") or "Indicador descritivo — não é probabilidade"
    km = "".join([
        f'<div class="km"><span class="km-l">Parede OI calls</span><span class="km-v">{wall_line("call", "oi")}</span><span class="km-s">Sem identidade de participante</span></div>',
        f'<div class="km"><span class="km-l">Parede exposição calls</span><span class="km-v">{wall_line("call", "exposure")}</span><span class="km-s">GEX bruto por strike</span></div>',
        f'<div class="km"><span class="km-l">Parede OI puts</span><span class="km-v">{wall_line("put", "oi")}</span><span class="km-s">Sem identidade de participante</span></div>',
        f'<div class="km"><span class="km-l">Parede exposição puts</span><span class="km-v">{wall_line("put", "exposure")}</span><span class="km-s">GEX bruto por strike</span></div>',
        f'<div class="km"><span class="km-l">Pin risk — OI ±1 strike</span><span class="km-v">{_fmt_pos_pct(pin.get("oi_fraction"))}</span><span class="km-s">Banda {band} · descritivo</span></div>',
        f'<div class="km"><span class="km-l">Pin risk — gamma bruto</span><span class="km-v">{_fmt_pos_pct(pin.get("gross_gamma_share"))}</span><span class="km-s">Dominante K{_fmt_pos(pin.get("dominant_strike"), 2)} · dist. {_fmt_pos(pin.get("distance_to_dominant_strike"), 2)}</span></div>',
        f'<div class="km"><span class="km-l">Spread mediano</span><span class="km-v">{("N/D" if finite_number(liq.get("spread_pct_median")) is None else _fmt_pos(liq.get("spread_pct_median"), 2) + "%")}</span><span class="km-s">OI cotado bilateral {_fmt_pos_pct(liq.get("quoted_oi_fraction"))} · unilaterais {liq.get("unilateral_count", 0)}</span></div>',
    ])
    persist = a.wall_persistence or {}
    def persist_line(key):
        item = persist.get(key) or {}
        if item.get("status") != "ok":
            return "N/D — " + str(item.get("reason") or "histórico insuficiente")
        speed = finite_number(item.get("speed_brl_per_session"))
        speed_txt = "N/D" if speed is None else f"{_fmt_pos(speed, 0)}/pregão"
        return (f"K{_fmt_pos(item.get('top_strike'), 2)} · {item.get('consecutive_sessions')} sessões · "
                f"velocidade {speed_txt} · dist. {_fmt_pos(item.get('distance_pct'), 2)}%")
    surprise = a.oi_surprise or {}
    if surprise.get("status") == "ok" and surprise.get("top"):
        sur_txt = "; ".join(
            f"{item.get('ticker')} ΔOI {_fmt_pos(item.get('delta_oi'), 0)} · score {_fmt_pos(item.get('score'), 2)}"
            for item in (surprise.get("top") or [])
        )
        sur_note = f"{surprise.get('available')}/{surprise.get('total')} contratos com surpresa disponível"
    else:
        sur_txt = "N/D — janela curta de sessões comparáveis"
        sur_note = "MAD zero ou histórico insuficiente mantém N/D"
    km += "".join([
        f'<div class="km"><span class="km-l">Persistência OI calls</span><span class="km-v">{persist_line("call_oi")}</span><span class="km-s">Sessões no topo; reinicia em lacuna</span></div>',
        f'<div class="km"><span class="km-l">Persistência OI puts</span><span class="km-v">{persist_line("put_oi")}</span><span class="km-s">Sessões no topo; reinicia em lacuna</span></div>',
        f'<div class="km"><span class="km-l">Persistência exposição calls</span><span class="km-v">{persist_line("call_exposure")}</span><span class="km-s">Velocidade em R$/pregão</span></div>',
        f'<div class="km"><span class="km-l">Persistência exposição puts</span><span class="km-v">{persist_line("put_exposure")}</span><span class="km-s">Velocidade em R$/pregão</span></div>',
        f'<div class="km"><span class="km-l">Surpresa de ΔOI</span><span class="km-v">{sur_txt}</span><span class="km-s">{sur_note}</span></div>',
    ])
    return (
        '<div class="criteria-box"><h3>Paredes, persistência, pin risk e liquidez</h3>'
        f'<div class="key-metrics">{km}</div>'
        f'<p class="note">{status}. Paredes e surpresa não identificam participante; o indicador de pin risk não é probabilidade sem validação histórica.</p></div>'
    )


def build_exp_card_html(a: ExpirationAnalysis, idx: int) -> str:
    """Gera o HTML de um painel de expiração (foco por vencimento)."""
    active = " is-active" if idx == 0 else ""
    if a.max_pain is None:
        meta_json = json.dumps({"gex": a.gex_data, "coverage": a.exposure_coverage}, allow_nan=False)
        return f'''<div class="exp-card exp-panel{active}" id="exp{idx}" data-exp-panel="{idx}">
          <div class="exp-header">
            <div>
              <h2>{a.label}</h2>
              <span class="exp-type-badge {'weekly' if 'Semanal' in a.exp_type else 'monthly'}">{a.exp_type}</span>
              <span class="dte-badge">{a.dte} DTE</span>
              <span class="dte-badge">{_fmt_date_br(a.exp_date)}</span>
            </div>
            <div class="exp-score" style="--sc-color:#7A7A78">
              <div class="score-pts"><strong>N/A</strong><span>pontos</span></div>
              <span class="verdict-label">OI incompleto</span>
            </div>
          </div>
          <div class="key-metrics">
            <div class="km"><span class="km-l">Preço de menor desembolso</span><span class="km-v">N/A</span></div>
            <div class="km"><span class="km-l">Spot</span><span class="km-v">R$ {a.spot:.2f}</span></div>
            <div class="km"><span class="km-l">Prazo</span><span class="km-v">{a.dte} DTE</span></div>
            <div class="km"><span class="km-l">OI total</span><span class="km-v">N/A</span></div>
          </div>
          <p class="note">Preço de menor desembolso e pontuação indisponíveis: OI incompleto neste vencimento.</p>
          <p class="note">GEX líquido observado: {_fmt_k(a.net_gex)}</p>
          <script type="application/json" class="exp-json">{meta_json}</script>
        </div>'''

    score_pts = f"{a.total_score}/{a.max_possible}"
    pcr = score_pcr(a.total_call_oi, a.total_put_oi).detail
    criteria_rows = ""
    for c in a.criteria:
        color = "#1D9E75" if c.pct >= 70 else "#D4870E" if c.pct >= 40 else "#C9403B"
        criteria_rows += f"""
        <div class="cr">
          <span class="cr-name">{c.label}</span>
          <span class="cr-det">{c.detail}</span>
          <div class="bar-track" aria-hidden="true"><div class="bar-fill" style="width:{c.pct:.1f}%;background:{color}"></div></div>
          <span class="cr-sc" style="color:{color}">{c.score}/{c.max_score} pts</span>
        </div>"""

    mp_json = json.dumps(a.mp_curve, allow_nan=False)
    gex_json = json.dumps(a.gex_data, allow_nan=False)
    coverage_json = json.dumps(a.exposure_coverage, allow_nan=False)
    meta_json = json.dumps({"gex": a.gex_data, "coverage": a.exposure_coverage,
                            "score_points": a.total_score, "max_points": a.max_possible}, allow_nan=False)
    min_loss = min((row["total_loss"] for row in a.mp_curve), default=None)
    min_loss_txt = _fmt_k(min_loss)
    top_gex = max((row for row in a.gex_data if row.get("net_gex") is not None),
                  key=lambda row: abs(row["net_gex"]), default=None)
    if top_gex is not None:
        fallback_gex = (f"Maior exposição líquida em R$ {top_gex['strike']:g}: "
                        f"{_fmt_k(top_gex['net_gex'])}; GEX líquido do vencimento: {_fmt_k(a.net_gex)}.")
    else:
        fallback_gex = f"GEX líquido do vencimento: {_fmt_k(a.net_gex)}."
    fallback_mp = (f"Mínimo de perda total em R$ {a.max_pain:.0f} "
                   f"(desembolso agregado na curva: {min_loss_txt}).")

    return f"""
    <div class="exp-card exp-panel{active}" id="exp{idx}" data-exp-panel="{idx}">
      <div class="exp-header">
        <div>
          <h2>{a.label}</h2>
          <span class="exp-type-badge {'weekly' if 'Semanal' in a.exp_type else 'monthly'}">{a.exp_type}</span>
          <span class="dte-badge">{a.dte} DTE</span>
          <span class="dte-badge">{_fmt_date_br(a.exp_date)}</span>
        </div>
        <div class="exp-score" style="--sc-color:{a.verdict_color}">
          <div class="score-pts"><strong>{score_pts}</strong><span>pontos</span></div>
          <span class="verdict-label">{a.verdict} · heurística</span>
        </div>
      </div>

      <div class="key-metrics">
        <div class="km"><span class="km-l">Preço de menor desembolso</span><span class="km-v">R$ {a.max_pain:.0f}</span><span class="km-s">Max Pain do vencimento</span></div>
        <div class="km"><span class="km-l">Spot</span><span class="km-v">R$ {a.spot:.2f}</span></div>
        <div class="km"><span class="km-l">Distância</span><span class="km-v" style="color:{a.verdict_color}">{a.distance_pct:+.2f}%</span><span class="km-s">{a.direction} do spot</span></div>
        <div class="km"><span class="km-l">Prazo</span><span class="km-v">{a.dte} DTE</span><span class="km-s">vence em {_fmt_date_br(a.exp_date)}</span></div>
        <div class="km"><span class="km-l">PCR (OI)</span><span class="km-v">{pcr}</span></div>
        <div class="km"><span class="km-l">GEX líquido</span><span class="km-v">{_fmt_k(a.net_gex)}</span></div>
      </div>

      <div class="criteria-box">
        <h3>Critérios descritivos — {score_pts} pontos (não é probabilidade)</h3>
        {criteria_rows}
      </div>

      {_position_section_html(a)}

      <div class="charts-row">
        <div class="mini-chart">
          <h4>Curva de desembolso no vencimento</h4>
          <canvas id="mp_{idx}" aria-label="Curva de perda total por strike no vencimento {a.label}"></canvas>
          <div class="chart-fallback">{fallback_mp}</div>
        </div>
        <div class="mini-chart">
          <h4>GEX líquido por strike</h4>
          <canvas id="gex_{idx}" aria-label="GEX líquido por strike no vencimento {a.label}"></canvas>
          <div class="chart-fallback">{fallback_gex}</div>
        </div>
      </div>

      <script type="application/json" class="exp-json">{meta_json}</script>
      <script>
      window.__painInit = window.__painInit || {{}};
      window.__painDone = window.__painDone || {{}};
      window.__painCharts = window.__painCharts || {{}};
      window.__painInit[{idx}] = function() {{
        if (window.__painDone[{idx}]) return;
        if (!window.Chart) {{ document.documentElement.classList.add('no-chart'); return; }}
        const MP = {mp_json};
        const GEX = {gex_json};
        const MP_S = {a.max_pain};
        const SPOT = {a.spot};
        const VC = '{a.verdict_color}';

        const mpChart = new Chart(document.getElementById('mp_{idx}'), {{
          type: 'line',
          data: {{
            labels: MP.map(d => d.strike),
            datasets: [
              {{ label:'Total', data: MP.map(d => d.total_loss), borderColor: VC,
                 backgroundColor: VC + '18', borderWidth: 1.8, fill: true, tension: 0.3,
                 pointRadius: 0, pointHoverRadius: 3 }},
              {{ label:'Call', data: MP.map(d => d.call_loss), borderColor: '#1D9E75',
                 borderWidth: 1, borderDash:[3,2], fill: false, tension: 0.3, pointRadius: 0 }},
              {{ label:'Put', data: MP.map(d => d.put_loss), borderColor: '#C9403B',
                 borderWidth: 1, borderDash:[3,2], fill: false, tension: 0.3, pointRadius: 0 }},
            ]
          }},
          options: {{
            responsive: true, maintainAspectRatio: false,
            interaction: {{ mode: 'index', intersect: false }},
            plugins: {{ legend: {{ display: true, position: 'top',
                         labels: {{ boxWidth: 8, padding: 8, font: {{ size: 9 }} }} }} }},
            scales: {{
              x: {{ ticks: {{ maxTicksLimit: 6, font: {{ size: 9, family: 'var(--mono)' }} }},
                    grid: {{ display: false }} }},
              y: {{ ticks: {{ callback: v => (v/1e6).toFixed(1)+'M',
                             font: {{ size: 9, family: 'var(--mono)' }} }},
                    grid: {{ color: 'rgba(128,128,128,0.12)' }} }}
            }}
          }},
          plugins: [{{
            afterDraw(chart) {{
              const xS = chart.scales.x, yS = chart.scales.y, ctx = chart.ctx;
              [{{ val: MP_S, color: VC, lbl: 'MP' }},
               {{ val: SPOT, color: '#3B7DD8', lbl: 'SPOT' }}].forEach(m => {{
                const i = MP.findIndex(d => d.strike >= m.val);
                if (i < 0) return;
                const x = xS.getPixelForValue(i);
                ctx.save(); ctx.strokeStyle = m.color; ctx.lineWidth = 1;
                ctx.setLineDash([3,2]); ctx.beginPath();
                ctx.moveTo(x, yS.top); ctx.lineTo(x, yS.bottom); ctx.stroke();
                ctx.fillStyle = m.color; ctx.font = "600 8px 'JetBrains Mono'";
                ctx.textAlign = 'center'; ctx.fillText(m.lbl, x, yS.top - 3);
                ctx.restore();
              }});
            }}
          }}]
        }});

        const gexColors = GEX.map(d => d.net_gex >= 0 ? 'rgba(29,158,117,0.7)' : 'rgba(201,64,59,0.7)');
        const gexChart = new Chart(document.getElementById('gex_{idx}'), {{
          type: 'bar',
          data: {{
            labels: GEX.map(d => d.strike),
            datasets: [{{ label:'Net GEX', data: GEX.map(d => d.net_gex),
                          backgroundColor: gexColors, borderRadius: 2, barPercentage: 0.85 }}]
          }},
          options: {{
            responsive: true, maintainAspectRatio: false,
            plugins: {{ legend: {{ display: false }} }},
            scales: {{
              x: {{ ticks: {{ maxTicksLimit: 6, font: {{ size: 9, family: 'var(--mono)' }} }},
                    grid: {{ display: false }} }},
              y: {{ ticks: {{ callback: v => {{
                       const a = Math.abs(v);
                       if (a>=1e6) return (v/1e6).toFixed(0)+'M';
                       if (a>=1e3) return (v/1e3).toFixed(0)+'k';
                       return Math.round(v);
                     }}, font: {{ size: 9, family: 'var(--mono)' }} }},
                    grid: {{ color: 'rgba(128,128,128,0.12)' }} }}
            }}
          }}
        }});
        window.__painCharts[{idx}] = {{ mp: mpChart, gex: gexChart }};
        window.__painDone[{idx}] = true;
      }};
      </script>
    </div>"""


def generate_dashboard(analyses: list[ExpirationAnalysis], spot_ref: float, ref_date: date, ref_tag: str) -> str:
    """Gera o HTML completo do dashboard multi-expiração com foco por vencimento."""
    tabs_html = ""
    rows_html = ""
    for i, a in enumerate(analyses):
        is_first = i == 0
        mp_txt = f"R$ {a.max_pain:.0f}" if a.max_pain is not None else "N/A"
        dist_txt = f"{a.distance_pct:+.2f}%" if a.distance_pct is not None else "N/A"
        direction_txt = a.direction if a.max_pain is not None else "N/A"
        score_txt = f"{a.total_score}/{a.max_possible} pts" if a.max_pain is not None else "N/A"
        date_br = _fmt_date_br(a.exp_date)
        color = a.verdict_color if a.max_pain is not None else "#7A7A78"
        tabs_html += f"""
          <button type="button" class="exp-tab{' is-active' if is_first else ''}" role="tab"
                  id="tab-exp{i}" aria-controls="exp{i}" aria-selected="{'true' if is_first else 'false'}"
                  tabindex="{'0' if is_first else '-1'}" data-exp-tab="{i}">
            <span class="tab-label">{a.label}</span>
            <span class="tab-sub">{date_br} · {a.dte} DTE</span>
            <span class="tab-score" style="color:{color}">{score_txt}</span>
          </button>"""
        rows_html += f"""
          <tr>
            <td>{a.label}</td>
            <td>{date_br}</td>
            <td>{a.dte} DTE</td>
            <td>{mp_txt}</td>
            <td>R$ {a.spot:.2f}</td>
            <td>{dist_txt}</td>
            <td>{direction_txt}</td>
            <td>{_fmt_k(a.net_gex)}</td>
            <td>{_fmt_oi_total(a)}</td>
            <td style="color:{color};font-weight:600">{score_txt}</td>
          </tr>"""

    warnings = sorted({warning for analysis in analyses for warning in analysis.warnings})
    warning_html = f'<div class="warnings" role="status">{ " · ".join(warnings) }</div>' if warnings else ""
    cards = "\n".join(build_exp_card_html(a, i) for i, a in enumerate(analyses))

    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>BOVA11 — Max Pain Relevance Indicator</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Instrument+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.js"></script>
<script src="shared.js"></script>
<script>document.documentElement.classList.add('js');</script>
<style>
:root {{
  --bg: #FAFAF8;
  --bg2: #F0EFEC;
  --bg3: #E5E4E0;
  --card: #FFFFFF;
  --border: rgba(0,0,0,0.08);
  --border2: rgba(0,0,0,0.12);
  --t1: #1A1A18;
  --t2: #5A5A58;
  --t3: #8A8A88;
  --green: #1D9E75;
  --lime: #6B9E1D;
  --amber: #D4870E;
  --red: #C9403B;
  --blue: #3B7DD8;
  --font: 'Instrument Sans', system-ui, sans-serif;
  --mono: 'JetBrains Mono', monospace;
}}
[data-theme="dark"] {{
  --bg: #08090C;
  --bg2: #0F1116;
  --bg3: #161921;
  --card: #111318;
  --border: rgba(255,255,255,0.055);
  --border2: rgba(255,255,255,0.10);
  --t1: #E4E2DB;
  --t2: #8A877F;
  --t3: #6E6B64;
}}
*,*::before,*::after {{ box-sizing:border-box; margin:0; padding:0; }}
html {{ scroll-behavior: smooth; max-width:100%; overflow-x:hidden; }}
body {{ background:var(--bg); color:var(--t1); font-family:var(--font); -webkit-font-smoothing:antialiased; max-width:100%; overflow-x:hidden; }}
img, canvas {{ max-width:100%; }}
button, select {{ font:inherit; }}
button:focus-visible, a:focus-visible, summary:focus-visible, select:focus-visible {{
  outline:2px solid var(--blue); outline-offset:2px;
}}

.shell {{ width:min(1200px, 100%); margin:0 auto; padding:clamp(18px,4vw,48px) clamp(12px,4vw,28px) 72px; }}
.top-bar {{
  display:flex; justify-content:space-between; align-items:flex-end;
  margin-bottom:24px; flex-wrap:wrap; gap:16px;
  border-bottom:1px solid var(--border); padding-bottom:20px;
}}
.top-bar h1 {{ font-size:clamp(22px,4vw,28px); font-weight:700; letter-spacing:-0.03em; line-height:1.1; }}
.top-bar h1 span {{ color:var(--t3); font-weight:400; }}
.top-bar .meta {{ font-size:12px; color:var(--t3); font-family:var(--mono); text-align:right; line-height:1.6; }}
.top-bar .meta a {{ color:var(--blue); text-decoration:none; display:inline-flex; align-items:center; min-height:44px; }}

/* Controls and summary table */
.summary-block {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:14px; margin-bottom:18px; min-width:0; }}
.summary-title {{ font-size:11px; font-weight:600; color:var(--t3); text-transform:uppercase; letter-spacing:0.06em; margin-bottom:10px; }}
.table-wrap {{ width:100%; max-width:100%; overflow-x:auto; -webkit-overflow-scrolling:touch; }}
table.summary-table {{ width:100%; min-width:820px; border-collapse:collapse; font-size:11px; }}
table.summary-table th {{ text-align:left; color:var(--t3); font-weight:600; padding:8px 8px; border-bottom:1px solid var(--border); white-space:nowrap; }}
table.summary-table td {{ padding:8px 8px; border-bottom:1px solid var(--border); font-family:var(--mono); white-space:nowrap; }}
table.summary-table tr:last-child td {{ border-bottom:none; }}

.exp-tabs {{ display:flex; gap:8px; overflow-x:auto; padding-bottom:6px; scrollbar-width:thin; }}
.exp-tab {{
  flex:1 0 auto; min-width:165px; min-height:64px; text-align:left;
  padding:9px 12px; border-radius:10px; background:var(--card);
  border:1px solid var(--border); cursor:pointer; color:var(--t1);
  display:flex; flex-direction:column; justify-content:center; gap:2px;
  transition:border-color 0.15s, background 0.15s;
}}
.exp-tab:hover {{ border-color:var(--border2); background:var(--bg2); }}
.exp-tab.is-active {{ border-color:var(--blue); box-shadow:inset 0 0 0 1px var(--blue); }}
.tab-label {{ font-size:12px; font-weight:600; }}
.tab-sub {{ font-size:10px; color:var(--t3); font-family:var(--mono); }}
.tab-score {{ font-size:12px; font-weight:700; font-family:var(--mono); }}

.warnings {{ margin-bottom:16px; padding:10px 12px; border:1px solid var(--amber); border-radius:8px; color:var(--t2); font-size:12px; }}

/* Cards */
.exp-panel {{ min-width:0; }}
html.js .exp-panel {{ display:none; }}
html.js .exp-panel.is-active {{ display:block; }}
.exp-card {{
  background:var(--card); border:1px solid var(--border);
  border-radius:16px; padding:clamp(14px,3vw,28px); margin-bottom:20px;
  animation: fadeUp 0.35s ease both; min-width:0;
}}
@keyframes fadeUp {{ from {{ opacity:0; transform:translateY(10px); }} to {{ opacity:1; transform:translateY(0); }} }}
.exp-header {{
  display:flex; justify-content:space-between; align-items:flex-start;
  margin-bottom:18px; flex-wrap:wrap; gap:12px;
}}
.exp-header h2 {{ font-size:clamp(17px,3vw,20px); font-weight:600; letter-spacing:-0.02em; margin-bottom:6px; }}
.exp-type-badge,.dte-badge {{
  display:inline-block; font-size:10px; font-weight:600; font-family:var(--mono);
  padding:3px 8px; border-radius:5px; text-transform:uppercase; letter-spacing:0.04em;
}}
.exp-type-badge.weekly {{ background:rgba(59,125,216,0.12); color:var(--blue); }}
.exp-type-badge.monthly {{ background:rgba(29,158,117,0.12); color:var(--green); }}
.dte-badge {{ background:var(--bg3); color:var(--t2); margin-left:4px; }}
.exp-score {{ display:flex; flex-direction:column; align-items:flex-end; gap:2px; }}
.score-pts {{ font-family:var(--mono); color:var(--sc-color); display:flex; align-items:baseline; gap:4px; }}
.score-pts strong {{ font-size:22px; line-height:1; }}
.score-pts span {{ font-size:11px; color:var(--t2); }}
.verdict-label {{ font-size:11px; font-weight:600; color:var(--sc-color); }}

.key-metrics {{
  display:grid; grid-template-columns:repeat(auto-fit,minmax(min(155px,100%),1fr));
  gap:8px; margin-bottom:18px;
}}
.km {{ background:var(--bg2); border-radius:8px; padding:10px 12px; display:flex; flex-direction:column; gap:2px; min-width:0; }}
.km-l {{ font-size:10px; color:var(--t3); text-transform:uppercase; letter-spacing:0.05em; font-weight:600; }}
.km-v {{ font-size:15px; font-weight:600; font-family:var(--mono); letter-spacing:-0.02em; }}
.km-s {{ font-size:10px; color:var(--t3); line-height:1.35; }}

.criteria-box {{ margin-bottom:18px; min-width:0; }}
.criteria-box h3 {{ font-size:11px; font-weight:600; color:var(--t3); text-transform:uppercase; letter-spacing:0.06em; margin-bottom:8px; }}
.cr {{
  display:grid; grid-template-columns:minmax(0,1.2fr) auto minmax(40px,80px) auto;
  align-items:center; gap:8px; padding:8px 0; border-bottom:1px solid var(--border);
}}
.cr:last-child {{ border-bottom:none; }}
.cr-name {{ font-size:12px; min-width:0; }}
.cr-det {{ font-size:10px; color:var(--t2); font-family:var(--mono); text-align:right; }}
.bar-track {{ height:4px; background:var(--bg3); border-radius:2px; overflow:hidden; }}
.bar-fill {{ height:100%; border-radius:2px; }}
.cr-sc {{ font-size:11px; font-weight:600; font-family:var(--mono); text-align:right; white-space:nowrap; }}
@media (max-width:540px) {{
  .cr {{ grid-template-columns:minmax(0,1fr) auto; row-gap:5px; }}
  .cr .bar-track {{ grid-column:1 / -1; order:3; }}
  .cr-det {{ text-align:left; }}
}}

.charts-row {{ display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:12px; }}
@media (max-width:700px) {{ .charts-row {{ grid-template-columns:minmax(0,1fr); }} }}
.mini-chart {{ background:var(--bg2); border-radius:10px; padding:14px; position:relative; height:230px; min-width:0; }}
.mini-chart h4 {{ font-size:10px; color:var(--t3); text-transform:uppercase; letter-spacing:0.05em; font-weight:600; margin-bottom:8px; }}
.mini-chart canvas {{ position:absolute; left:14px; right:14px; bottom:14px; top:40px; width:calc(100% - 28px) !important; height:calc(100% - 54px) !important; }}
.chart-fallback {{ display:none; font-size:11px; color:var(--t2); line-height:1.55; padding-top:4px; }}
.no-chart .chart-fallback {{ display:block; }}
.no-chart .mini-chart canvas {{ display:none; }}
.no-chart .mini-chart {{ height:auto; min-height:0; }}
.note {{ font-size:11px; color:var(--t2); line-height:1.6; margin:8px 0; }}

/* Guide box */
.guide-box {{ margin:0 0 20px; border:1px solid var(--border); border-radius:12px; background:var(--card); overflow:hidden; }}
.guide-box summary {{ padding:12px 16px; min-height:44px; display:flex; align-items:center; cursor:pointer; font-size:13px; font-weight:600; color:var(--t2); list-style:none; user-select:none; }}
.guide-box summary::-webkit-details-marker {{ display:none; }}
.guide-box[open] summary {{ border-bottom:1px solid var(--border); color:var(--t1); }}
.guide-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(min(260px,100%),1fr)); gap:1px; background:var(--border); }}
.gi {{ background:var(--bg2); padding:12px 15px; font-size:12px; color:var(--t2); line-height:1.55; }}
.gi b {{ color:var(--t1); display:block; margin-bottom:3px; }}

/* Theme toggle */
.theme-toggle {{
  position:fixed; top:12px; right:12px; z-index:999; min-width:44px; min-height:44px;
  background:var(--card); border:1px solid var(--border); border-radius:8px;
  padding:8px 12px; cursor:pointer; font-size:14px; font-weight:600; color:var(--t2);
}}
.theme-toggle:hover {{ border-color:var(--blue); color:var(--blue); background:var(--bg2); }}

.footer {{ text-align:center; padding:24px 0 0; margin-top:12px; border-top:1px solid var(--border); font-size:11px; color:var(--t3); line-height:1.8; }}
</style>
</head>
<body>
<button class="theme-toggle" id="theme-toggle" onclick="toggleTheme()" aria-label="Alternar tema claro e escuro" title="Alternar tema">◐</button>

<div class="shell">
  <div class="top-bar">
    <div>
      <h1>BOVA11 <span>Max Pain Relevance</span></h1>
      <div class="meta">Data-base: {_fmt_date_br(ref_date.isoformat())} ({ref_tag}) · Spot: R$ {spot_ref:.2f}</div>
    </div>
    <div class="meta"><a href="bova11_gravity_map.html">Mapa Gravitacional →</a></div>
  </div>

  {warning_html}

  <div class="summary-block">
    <div class="summary-title">Vencimentos ativos — inventário comum em ordem de data</div>
    <div class="table-wrap">
      <table class="summary-table">
        <thead><tr><th>Vencimento</th><th>Data</th><th>Prazo</th><th>Menor desembolso</th><th>Spot</th><th>Distância</th><th>Posição</th><th>GEX líquido</th><th>OI total</th><th>Pontos</th></tr></thead>
        <tbody>{rows_html}</tbody>
      </table>
    </div>
  </div>

  <div class="summary-block">
    <div class="summary-title">Foco por vencimento</div>
    <div class="exp-tabs" role="tablist" aria-label="Selecionar vencimento em foco">{tabs_html}</div>
  </div>

  <details class="guide-box">
    <summary>📖 Como ler — pontuação heurística de 0 a 70 pontos (não é probabilidade)</summary>
    <div class="guide-grid">
      <div class="gi"><b>Preço de menor desembolso (Max Pain)</b>
        Strike que minimiza a soma dos valores intrínsecos de calls e puts ponderados pelo OI observado no vencimento. É um nível descritivo da cadeia, não uma previsão de fechamento.</div>
      <div class="gi"><b>Distância e prazo</b>
        Distância entre spot de referência e o preço de menor desembolso. O prazo em DTE vem do calendário e do inventário de vencimentos, incluindo a virada de ano.</div>
      <div class="gi"><b>Critérios e pontos</b>
        Sete critérios somam até 70 pontos. A pontuação é uma heurística para comparar vencimentos; não representa probabilidade, garantia de pinning nem recomendação.</div>
      <div class="gi"><b>Curvatura do vale</b>
        Quão acentuado é o aumento da perda total ao redor do strike de menor desembolso. Descreve a sensibilidade da curva de OI no vencimento.</div>
      <div class="gi"><b>GEX líquido</b>
        Soma de gamma × OI × spot² × 0,01 com sinal oposto para puts. GEX positivo e negativo descrevem o perfil de hedge estático observado, sem determinar o movimento futuro.</div>
      <div class="gi"><b>Concentração de OI e PCR</b>
        A concentração mede a parcela do OI em ±R$2 do preço de menor desembolso. O PCR é a razão entre OI de puts e calls. Ambos são descritivos.</div>
      <div class="gi"><b>Atividade de volume vs OI</b>
        Relação entre o volume observado e o OI total. Sem arquivo de volume válido, o critério fica indisponível e não é tratado como zero.</div>
    </div>
  </details>

  {cards}

  <div class="footer">
    BOVA11 Max Pain Relevance Indicator — Análise descritiva de opções B3<br>
    Pontuação heurística em pontos; não é probabilidade nem constitui recomendação de investimento.
  </div>
</div>

<script>
(function() {{
  const tabs = Array.from(document.querySelectorAll('[data-exp-tab]'));
  const panels = Array.from(document.querySelectorAll('[data-exp-panel]'));
  let active = 0;

  function activate(idx, focusTab) {{
    if (!panels.length) return;
    idx = Math.max(0, Math.min(panels.length - 1, idx));
    active = idx;
    panels.forEach((panel, i) => {{
      const on = i === idx;
      panel.hidden = !on;
      panel.classList.toggle('is-active', on);
    }});
    tabs.forEach((tab, i) => {{
      const on = i === idx;
      tab.classList.toggle('is-active', on);
      tab.setAttribute('aria-selected', on ? 'true' : 'false');
      tab.tabIndex = on ? 0 : -1;
      if (on && focusTab) tab.focus();
    }});
    if (window.__painInit && window.__painInit[idx]) window.__painInit[idx]();
    if (!window.Chart) document.documentElement.classList.add('no-chart');
    window.requestAnimationFrame(() => {{
      const charts = (window.__painCharts || {{}})[idx];
      if (charts) Object.values(charts).forEach(chart => {{ try {{ chart.resize(); }} catch (e) {{}} }});
    }});
  }}

  tabs.forEach((tab, i) => {{
    tab.addEventListener('click', () => activate(i, false));
    tab.addEventListener('keydown', ev => {{
      if (ev.key === 'ArrowRight') {{ ev.preventDefault(); activate((i + 1) % tabs.length, true); }}
      else if (ev.key === 'ArrowLeft') {{ ev.preventDefault(); activate((i - 1 + tabs.length) % tabs.length, true); }}
      else if (ev.key === 'Home') {{ ev.preventDefault(); activate(0, true); }}
      else if (ev.key === 'End') {{ ev.preventDefault(); activate(tabs.length - 1, true); }}
    }});
  }});

  if (!window.Chart) document.documentElement.classList.add('no-chart');
  activate(0, false);
}})();
</script>
</body>
</html>"""


# ─────────────────────────────────────────────────────────────
# 7.  MAIN
# ─────────────────────────────────────────────────────────────

def main():
    import argparse
    parser = argparse.ArgumentParser(description="BOVA11 Max Pain Indicator")
    parser.add_argument("--data-dir", default=".", help="Diretório com os CSVs")
    parser.add_argument("--output", default="bova11_dashboard.html")
    parser.add_argument("--ref-date", default="2026-03-24", help="Data de referência (YYYY-MM-DD)")
    parser.add_argument("--ref-tag", default="", help="Tag original do CSV (ex: 25posmar). Se vazio, deriva da data.")
    parser.add_argument("--spot", type=float, default=None, help="Spot price (se vazio, infere do delta ATM)")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    ref = datetime.strptime(args.ref_date, "%Y-%m-%d").date()
    _meses = {1:"jan",2:"fev",3:"mar",4:"abr",5:"mai",6:"jun",
              7:"jul",8:"ago",9:"set",10:"out",11:"nov",12:"dez"}
    ref_tag = args.ref_tag if args.ref_tag else f"{ref.day}{_meses[ref.month]}"
    expirations = _discover_expirations(data_dir, ref_tag, ref)
    missing = [entry["raw_label"] for entry in expirations
               if not entry.get("file") and (entry["exp_date"] or ref.isoformat()) > ref.isoformat()]

    analyses = []
    for exp in expirations:
        if exp["exp_date"] and exp["exp_date"] <= ref.isoformat():
            continue
        if not exp.get("file"):
            print(f"  ⚠ Fechamento ausente: {exp['label']}, pulando...")
            continue
        print(f"  → Analisando {exp['label']}...")
        a = analyze_expiration(data_dir, exp, ref, spot=args.spot)
        if a is None:
            print("    ⚠ Sem dados, pulando...")
            continue
        a.warnings.extend("Vencimento ativo ausente: " + label for label in missing)
        analyses.append(a)
        print(f"    MP={_fmt_k(a.max_pain)}  Spot≈R${a.spot:.0f}  Pontos={a.total_score}/{a.max_possible}  → {a.verdict}")

    if not analyses:
        print("Nenhum vencimento encontrado. Verifique o diretório.")
        sys.exit(1)

    spot_ref = args.spot if args.spot else analyses[0].spot
    html = generate_dashboard(analyses, spot_ref, ref, ref_tag)
    out = Path(args.output)
    out.write_text(html, encoding="utf-8")
    print(f"\n✓ Dashboard salvo em: {out.resolve()}")


if __name__ == "__main__":
    main()
