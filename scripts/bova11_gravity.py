"""
BOVA11 — Mapa Gravitacional Completo
======================================
Calcula μ OI, μ GEX, μ DEX, max pain, convergência entre centros,
distribuição estatística, sentimento e gera dashboard HTML.

Dependências: pandas, numpy, scipy
"""

from __future__ import annotations

from bova11_shared import parse_br_number, parse_b3_close_csv, tag_to_iso
from bova11_position_changes import (
    aggregate_walls, build_oi_surprises, history_oi_changes, liquidity_summary,
    load_wall_history, pin_risk, wall_persistence,
)
from bova11_expiry_family import finite_number, deduplicate_option_rows, raw_exposures_by_strike, weighted_atm_iv, week_from_label, expiration_inventory
import glob, json, math, re, sys
from dataclasses import dataclass, field
from datetime import datetime, date
from pathlib import Path
from typing import Optional
import numpy as np
import pandas as pd
from scipy import stats as sp_stats
from scipy.optimize import curve_fit

try:
    from .bova11_expiry_family import collapse_option_rows_by_strike, filter_expiry_family
except ImportError:
    from bova11_expiry_family import collapse_option_rows_by_strike, filter_expiry_family


# ═══════════════════════════════════════════════════════════════
# 1. PARSER B3
# ═══════════════════════════════════════════════════════════════

def _p(raw):
    return finite_number(parse_br_number(raw, none_on_blank=True))


def load_b3(path: Path, *, ref_date=None) -> pd.DataFrame:
    rows = [row for row in parse_b3_close_csv(str(path), ref_date=ref_date) if row["strike"] and row["strike"] > 0]
    return pd.DataFrame(rows)


def infer_spot(df: pd.DataFrame) -> float:
    if df.empty:
        return 0.0
    valid = df.dropna(subset=["call_delta"])
    if valid.empty:
        return float(df["strike"].median())
    idx = (valid["call_delta"] - 0.50).abs().idxmin()
    return float(valid.loc[idx, "strike"])


# ═══════════════════════════════════════════════════════════════
# 2. MAX PAIN
# ═══════════════════════════════════════════════════════════════

def calc_max_pain(df: pd.DataFrame) -> tuple[pd.DataFrame, float, float]:
    """Implementação vetorizada v2 do anexo."""
    df = collapse_option_rows_by_strike(df)
    if df.empty or df[["call_oi", "put_oi"]].isna().any().any():
        return pd.DataFrame(columns=["strike", "call_loss", "put_loss", "total_loss"]), None, None
    strikes = np.array(sorted(df["strike"].unique()))
    call_oi = df.groupby("strike")["call_oi"].sum().reindex(strikes).fillna(0).values
    put_oi = df.groupby("strike")["put_oi"].sum().reindex(strikes).fillna(0).values

    diff = strikes[:, None] - strikes[None, :]
    call_loss = (np.maximum(diff, 0) * call_oi).sum(axis=1)
    put_loss = (np.maximum(-diff, 0) * put_oi).sum(axis=1)
    total_loss = call_loss + put_loss

    idx = int(np.argmin(total_loss))
    curve = pd.DataFrame({
        "strike": strikes,
        "call_loss": call_loss,
        "put_loss": put_loss,
        "total_loss": total_loss,
    })
    return curve, float(strikes[idx]), float(total_loss[idx])


# ═══════════════════════════════════════════════════════════════
# 3. GEX / DEX CALCULATION
# ═══════════════════════════════════════════════════════════════

def calc_exposures(df: pd.DataFrame, spot: float) -> pd.DataFrame:
    """Calcula GEX e DEX por strike."""
    out = raw_exposures_by_strike(df, spot, include_delta=True)
    out["abs_gex"] = out["net_gex"].abs()
    out["abs_dex"] = out["net_dex"].abs()
    return out


def calc_mu_gex(exp_df: pd.DataFrame) -> float:
    """Centro de massa ponderado por |GEX|."""
    w = exp_df["abs_gex"].values
    if w.sum() == 0: return 0.0
    return float(np.average(exp_df["strike"].values, weights=w))


def calc_mu_dex(exp_df: pd.DataFrame) -> float:
    """Centro de massa ponderado por |DEX|."""
    w = exp_df["abs_dex"].values
    if w.sum() == 0: return 0.0
    return float(np.average(exp_df["strike"].values, weights=w))


def find_gex_flip(exp_df: pd.DataFrame, spot: float) -> Optional[float]:
    """Raiz de GEX(S), nunca cruzamento da contribuição por strike."""
    from bova11_shared import find_profile_roots
    rows = exp_df.to_dict("records") if isinstance(exp_df, pd.DataFrame) else exp_df
    if not rows or "spot" not in rows[0]:
        return None
    roots = find_profile_roots(rows)
    return min(roots, key=lambda root: abs(root - spot)) if roots else None


# ═══════════════════════════════════════════════════════════════
# 4. STATISTICAL DISTRIBUTION
# ═══════════════════════════════════════════════════════════════

@dataclass
class FullAnalysis:
    """Resultado completo de um vencimento."""
    label: str = ""
    exp_date: str = ""
    exp_type: str = ""
    dte: int = 0
    spot: float = 0

    # Centers
    max_pain: float = 0
    mu_oi: float = 0
    mu_oi_call: float = 0
    mu_oi_put: float = 0
    mu_gex: float = 0
    mu_dex: float = 0
    gex_flip: Optional[float] = None
    gex_flips: list = field(default_factory=list)
    model_iv_coverage: float = 0
    model_regime: str = "Indisponível"
    exposure_coverage: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)

    # Convergence
    convergence_score: float = 0   # 0-100
    convergence_label: str = ""
    convergence_detail: str = ""
    max_spread: float = 0          # max distance between any two centers

    # Distribution stats
    sigma_oi: float = 0
    skewness: float = 0
    kurtosis: float = 0
    excess_kurtosis: float = 0
    hhi: float = 0
    gini: float = 0
    entropy: float = 0
    entropy_ratio: float = 0
    normal_r2: float = 0
    normal_fit_y: list = field(default_factory=list)
    pct_1std: float = 0
    pct_2std: float = 0

    # Sentiment
    sentiment: str = ""          # "Bullish" / "Bearish" / "Neutro"
    sentiment_score: float = 0   # -100 to +100
    sentiment_detail: str = ""

    # Attraction
    attraction_direction: str = "" # "para cima" / "para baixo" / "pinning"
    attraction_coherent: bool = False
    attraction_detail: str = ""

    # Totals
    total_oi: float = 0
    net_gex: float = 0
    net_dex: float = 0

    # Chart data
    strikes: list = field(default_factory=list)
    call_oi: list = field(default_factory=list)
    put_oi: list = field(default_factory=list)
    total_oi_arr: list = field(default_factory=list)
    gex_data: list = field(default_factory=list)
    dex_data: list = field(default_factory=list)
    mp_curve: list = field(default_factory=list)
    residuals: list = field(default_factory=list)
    walls: dict = field(default_factory=dict)
    pin_risk: dict = field(default_factory=dict)
    liquidity: dict = field(default_factory=dict)
    wall_persistence: dict = field(default_factory=dict)
    oi_surprise: dict = field(default_factory=dict)


def gaussian(x, amp, mu, sigma):
    return amp * np.exp(-0.5 * ((x - mu) / sigma) ** 2)


def run_full_analysis(df: pd.DataFrame, spot: float, mp: float, mp_loss: float,
                      curve: pd.DataFrame, exp_df: pd.DataFrame,
                      label: str, exp_date: str, exp_type: str, dte: int) -> FullAnalysis:
    a = FullAnalysis(label=label, exp_date=exp_date, exp_type=exp_type, dte=dte, spot=spot)
    a.max_pain = mp

    # Ordem consistente por strike para métricas e charts
    df = df.sort_values("strike").reset_index(drop=True)
    exp_df = exp_df.sort_values("strike").reset_index(drop=True)
    curve = curve.sort_values("strike").reset_index(drop=True)

    strikes = df["strike"].values
    call_oi = df["call_oi"].values
    put_oi = df["put_oi"].values
    total_oi = call_oi + put_oi
    n = len(strikes)

    a.strikes = strikes.tolist()
    a.call_oi = call_oi.tolist()
    a.put_oi = put_oi.tolist()
    a.total_oi_arr = total_oi.tolist()
    a.total_oi = float(total_oi.sum())
    a.mp_curve = curve.to_dict("records")

    a.exposure_coverage = dict(exp_df.attrs)
    a.net_gex = float(exp_df["net_gex"].sum()) if exp_df["net_gex"].notna().all() else None
    a.net_dex = float(exp_df["net_dex"].sum()) if exp_df["net_dex"].notna().all() else None
    clean_exposures = exp_df.astype(object).where(exp_df.notna(), None)
    a.gex_data = clean_exposures[["strike","call_gex","put_gex","net_gex"]].to_dict("records")
    a.dex_data = clean_exposures[["strike","call_dex","put_dex","net_dex"]].to_dict("records")
    if df[["call_oi", "put_oi"]].isna().any().any():
        a.total_oi = a.mu_oi = a.mu_oi_call = a.mu_oi_put = None
        a.max_pain = None
        a.call_oi = [finite_number(value) for value in call_oi]
        a.put_oi = [finite_number(value) for value in put_oi]
        a.total_oi_arr = [finite_number(value) for value in total_oi]
        a.warnings.append("OI incompleto: distribuição, Max Pain e convergência N/A.")
        return a
    a.mu_oi = float(np.average(strikes, weights=total_oi)) if a.total_oi else None
    a.mu_gex = calc_mu_gex(exp_df) if a.net_gex is not None else None
    a.mu_dex = calc_mu_dex(exp_df) if a.net_dex is not None else None
    if a.net_gex is None or a.net_dex is None:
        a.warnings.append("Greeks incompletos: exposição e convergência N/A.")
        return a
    if a.total_oi == 0 or n < 3:
        return a
    w = total_oi / a.total_oi
    a.mu_oi_call = float(np.average(strikes, weights=call_oi)) if call_oi.sum() > 0 else 0
    a.mu_oi_put = float(np.average(strikes, weights=put_oi)) if put_oi.sum() > 0 else 0

    # ── Distribution stats ──
    var = float(np.average((strikes - a.mu_oi) ** 2, weights=total_oi))
    a.sigma_oi = math.sqrt(var) if var > 0 else 0.01

    if a.sigma_oi > 0:
        z = (strikes - a.mu_oi) / a.sigma_oi
        a.skewness = float(np.average(z**3, weights=total_oi))
        a.kurtosis = float(np.average(z**4, weights=total_oi))
        a.excess_kurtosis = a.kurtosis - 3.0

    a.hhi = float(np.sum(w**2))
    sorted_oi = np.sort(total_oi)
    cum = np.cumsum(sorted_oi)
    a.gini = float(1 - 2 * np.sum(cum) / (n * cum[-1]) + 1/n) if cum[-1] > 0 else 0
    w_pos = w[w > 0]
    a.entropy = float(-np.sum(w_pos * np.log2(w_pos)))
    max_e = math.log2(n) if n > 1 else 1
    a.entropy_ratio = a.entropy / max_e

    mask1 = np.abs(strikes - mp) <= a.sigma_oi
    mask2 = np.abs(strikes - mp) <= 2 * a.sigma_oi
    a.pct_1std = float(total_oi[mask1].sum() / a.total_oi * 100)
    a.pct_2std = float(total_oi[mask2].sum() / a.total_oi * 100)

    # Normal fit
    try:
        popt, _ = curve_fit(gaussian, strikes, total_oi,
                            p0=[total_oi.max(), a.mu_oi, a.sigma_oi], maxfev=5000)
        fitted = gaussian(strikes, *popt)
        a.normal_fit_y = fitted.tolist()
        a.residuals = (total_oi - fitted).tolist()
        ss_res = np.sum((total_oi - fitted)**2)
        ss_tot = np.sum((total_oi - total_oi.mean())**2)
        a.normal_r2 = float(1 - ss_res / ss_tot) if ss_tot > 0 else 0
    except:
        a.normal_fit_y = [0] * n
        a.residuals = total_oi.tolist()

    # ── CONVERGENCE ──
    centers = [c for c in [mp, a.mu_oi, a.mu_gex, a.mu_dex] if c > 0]
    if len(centers) >= 3:
        spread = max(centers) - min(centers)
        a.max_spread = spread
        # Score: 100 when all centers within R$0.5, 0 when spread > R$8
        a.convergence_score = max(0, min(100, (1 - spread / 8) * 100))
        if a.convergence_score >= 75:
            a.convergence_label = "Forte convergência"
        elif a.convergence_score >= 50:
            a.convergence_label = "Convergência moderada"
        elif a.convergence_score >= 25:
            a.convergence_label = "Convergência fraca"
        else:
            a.convergence_label = "Divergência"

        parts = []
        if abs(mp - a.mu_oi) <= 1.5:
            parts.append("MP ≈ μOI")
        if abs(mp - a.mu_gex) <= 1.5:
            parts.append("MP ≈ μGEX")
        if abs(a.mu_oi - a.mu_gex) <= 1.5:
            parts.append("μOI ≈ μGEX")
        a.convergence_detail = " · ".join(parts) if parts else f"Spread de R${spread:.1f} entre centros"

    # ── SENTIMENT ──
    # Composite: skewness + PCR + mu_call vs mu_put position + net_dex sign
    pcr = put_oi.sum() / call_oi.sum() if call_oi.sum() > 0 else 1
    sent_points = 0.0

    # Skewness: negative = bearish puts heavy
    sent_points += -a.skewness * 20  # skew -1 → +20 bearish

    # PCR: > 1.2 bearish, < 0.8 bullish
    if pcr > 1.2:   sent_points += min((pcr - 1) * 15, 30)
    elif pcr < 0.8: sent_points -= min((1 - pcr) * 15, 30)

    # mu_call vs mu_put relative to spot
    call_above = (a.mu_oi_call - spot) / spot * 100
    put_below = (spot - a.mu_oi_put) / spot * 100
    if put_below > call_above + 1:
        sent_points += 10  # puts more OTM = hedging = bearish tilt
    elif call_above > put_below + 1:
        sent_points -= 10

    # Net DEX: negative = net short delta = bearish pressure
    if a.net_dex < 0: sent_points += 10
    elif a.net_dex > 0: sent_points -= 10

    a.sentiment_score = max(-100, min(100, sent_points))
    if a.sentiment_score > 15:
        a.sentiment = "Bearish"
    elif a.sentiment_score < -15:
        a.sentiment = "Bullish"
    else:
        a.sentiment = "Neutro"

    a.sentiment_detail = (f"Skew {a.skewness:+.2f} · PCR {pcr:.2f} · "
                          f"μCall R${a.mu_oi_call:.0f} · μPut R${a.mu_oi_put:.0f}")

    # ── ATTRACTION ──
    mp_above_spot = mp > spot
    if abs(mp - spot) / spot * 100 < 0.3:
        a.attraction_direction = "pinning"
    elif mp_above_spot:
        a.attraction_direction = "para cima"
    else:
        a.attraction_direction = "para baixo"

    # Coherent if sentiment and mp direction align, or if neutral
    if a.sentiment == "Neutro":
        a.attraction_coherent = True
        a.attraction_detail = "Sentimento neutro — sem resistência ao max pain"
    elif a.sentiment == "Bearish" and not mp_above_spot:
        a.attraction_coherent = True
        a.attraction_detail = "Sentimento bear + MP abaixo = forças alinhadas ↓"
    elif a.sentiment == "Bullish" and mp_above_spot:
        a.attraction_coherent = True
        a.attraction_detail = "Sentimento bull + MP acima = forças alinhadas ↑"
    else:
        a.attraction_coherent = False
        if a.sentiment == "Bearish":
            a.attraction_detail = "Sentimento bear vs MP acima — forças opostas"
        else:
            a.attraction_detail = "Sentimento bull vs MP abaixo — forças opostas"

    return a


# ═══════════════════════════════════════════════════════════════
# 5. CONFIG & ORCHESTRATOR
# ═══════════════════════════════════════════════════════════════

# Mapeamento vencimento → data de expiração (atualizar quando novos vencimentos aparecerem)
VENC_DATES = {
    "27 mar w4":     "2026-03-27",
    "2 abr w1":      "2026-04-02",
    "10 abr w2":     "2026-04-10",
    "17 abr mensal": "2026-04-17",
    "24 abr w2":     "2026-04-24",
    "30 abr w5":     "2026-04-30",
    "15 mai mensal": "2026-05-15",
}

MESES_PT = {
    "jan": "Jan", "fev": "Fev", "mar": "Mar", "abr": "Abr",
    "mai": "Mai", "jun": "Jun", "jul": "Jul", "ago": "Ago",
    "set": "Set", "out": "Out", "nov": "Nov", "dez": "Dez",
}


def _tag_from_filename(fname: str) -> str:
    m = re.search(r'fechamento__([a-zA-Z0-9]+)_(?:Volume_)?\.csv$', fname)
    if m: return m.group(1)
    m = re.search(r'fechamento \(([a-zA-Z0-9]+)(?:\s+Volume)?\)\.csv$', fname)
    if m: return m.group(1)
    return ""


def _label_from_filename(fname: str) -> str:
    fname = Path(fname).name
    m = re.match(r'venc_(.+?)_fechamento__', fname)
    if m: return m.group(1).replace("_", " ").lower()
    m = re.match(r'venc (.+?) fechamento', fname)
    if m: return m.group(1).lower()
    return ""


def _exp_type(label: str) -> str:
    week = week_from_label(label)
    return f"Semanal {week}" if week else "Mensal"


def _fmt_label(raw: str) -> str:
    """'27 mar w4' → '27 Mar — W4', '17 abr mensal' → '17 Abr — Mensal'"""
    parts = raw.strip().split()
    out = []
    for p in parts:
        lp = p.lower()
        if lp in MESES_PT:
            out.append(MESES_PT[lp])
        elif lp.startswith("w") and lp[1:].isdigit():
            out.append("— " + p.upper())
        elif lp == "mensal":
            out.append("— Mensal")
        else:
            out.append(p.capitalize())
    return " ".join(out)

def _resolve_exp_date(label_raw: str, ref: Optional[date] = None) -> str:
    from bova11_shared import expiry_label_to_iso_nearest
    return expiry_label_to_iso_nearest(label_raw, ref or date.today()) or ""


def discover_expirations(data_dir: Path, ref_tag: str, ref: Optional[date] = None) -> list[dict]:
    """Inventário comum de vencimentos para a tag de referência."""
    reference = ref.isoformat() if ref else tag_to_iso(ref_tag)
    if not reference:
        return []
    expirations = []
    for entry in expiration_inventory(Path(data_dir).resolve(), ref_tag, reference):
        label_raw = str(entry.get("label") or "").replace("_", " ").strip()
        if not label_raw:
            continue
        expirations.append({
            "label":    _fmt_label(label_raw),
            "raw_label": label_raw,
            "exp_date": entry.get("exp_date") or "",
            "type":     _exp_type(label_raw),
            "file":     entry.get("close"),
            "vol":      entry.get("volume"),
        })
    expirations.sort(key=lambda x: (x["exp_date"] or "9999-99-99", x["label"]))
    return expirations


def analyze_all(data_dir: Path, ref: date, ref_tag: str, spot_override: Optional[float] = None) -> list[FullAnalysis]:
    from bova11_tex_dex_vex import gamma_profile_summary
    expirations = discover_expirations(data_dir, ref_tag, ref)
    missing = [cfg["raw_label"] for cfg in expirations
               if not cfg.get("file") and (cfg["exp_date"] or ref.isoformat()) > ref.isoformat()]
    if not expirations:
        print(f"  ⚠ Nenhum CSV encontrado para tag '{ref_tag}' em {data_dir}")
        return []
    results = []
    for cfg in expirations:
        if cfg["exp_date"] and cfg["exp_date"] <= ref.isoformat():
            continue
        if not cfg.get("file"):
            print(f"  ⚠ Fechamento ausente para {cfg['label']}, pulando...")
            continue
        f = Path(cfg["file"])
        if not f.is_absolute():
            f = data_dir / f
        if not f.is_file():
            print(f"  ⚠ {f} não encontrado"); continue
        print(f"  → {cfg['label']}...")
        df_raw = load_b3(f, ref_date=ref.isoformat())
        if df_raw.empty:
            missing.append(_label_from_filename(f))
            print("    ⚠ Sem dados, pulando...")
            continue
        df_raw = filter_expiry_family(df_raw, cfg["exp_date"], cfg["type"])
        if df_raw.empty:
            missing.append(_label_from_filename(f))
            print("    ⚠ Nenhuma linha compatível com a família do vencimento, pulando...")
            continue
        df = collapse_option_rows_by_strike(df_raw)
        if df.empty:
            print("    ⚠ Sem strikes válidos após consolidar, pulando...")
            continue
        spot = spot_override if spot_override is not None else infer_spot(df)
        if cfg["exp_date"]:
            dte = max((datetime.strptime(cfg["exp_date"], "%Y-%m-%d").date() - ref).days, 0)
        else:
            dte = 0
        curve, mp, mp_loss = calc_max_pain(df)
        exp_df = calc_exposures(df_raw, spot)

        a = run_full_analysis(df, spot, mp, mp_loss, curve, exp_df,
                              cfg["label"], cfg["exp_date"], cfg["type"], dte)

        model_rows = [{"strike":row["strike"], "c_oi":row["call_oi"], "p_oi":row["put_oi"], "c_iv":row["call_iv"], "p_iv":row["put_iv"]}
                      for row in deduplicate_option_rows(df_raw).to_dict("records")]
        model = gamma_profile_summary(model_rows, cfg["raw_label"], ref_tag, spot)
        a.gex_flip, a.gex_flips = model["flip"], model["flips"]
        a.model_iv_coverage, a.model_regime = model["iv_coverage"], model["regime"]
        position_rows = [dict(row, expiry_date=cfg["exp_date"]) for row in df.to_dict("records")]
        a.walls = aggregate_walls(position_rows, spot=spot, session_date=ref.isoformat())
        a.pin_risk = pin_risk(position_rows, spot=spot, session_date=ref.isoformat())
        a.liquidity = liquidity_summary(position_rows, session_date=ref.isoformat())["summary"]
        history_prev = load_wall_history(
            data_dir, cfg.get("raw_label") or cfg["label"], ref.isoformat(), spot=spot,
            exp_date=cfg.get("exp_date"), exp_type=cfg.get("type"), max_sessions=20,
        )
        current_snapshot = {"date": ref.isoformat(), "spot": spot, "records": position_rows}
        full_history = history_prev + [current_snapshot]
        a.wall_persistence = {
            f"{side}_{kind}": wall_persistence(full_history, side=side, wall_type=kind)
            for side in ("call", "put") for kind in ("oi", "exposure")
        }
        history_changes = history_oi_changes(full_history)
        current_changes = history_changes.get(ref.isoformat(), [])
        prior_changes = {d: rows for d, rows in history_changes.items() if d < ref.isoformat()}
        surprises = build_oi_surprises(
            current_changes, prior_changes, forward=spot, session_date=ref.isoformat(),
        )
        valid_surprises = [item for item in surprises if item.get("status") == "ok"]
        a.oi_surprise = {
            "available": len(valid_surprises),
            "total": len(surprises),
            "top": sorted(valid_surprises, key=lambda item: abs(item.get("score") or 0.0), reverse=True)[:3],
            "status": "ok" if valid_surprises else "N/D",
        }
        a.warnings.extend("Vencimento ativo ausente: " + label for label in missing)
        print(f"    MP={_fk(a.max_pain)}  μOI={_fk(a.mu_oi)}  μGEX={_fk(a.mu_gex)}  μDEX={_fk(a.mu_dex)}")
        print(f"    Convergência: {a.convergence_score:.0f}/100 pontos ({a.convergence_label})")
        print(f"    Sentimento: {a.sentiment} ({a.sentiment_score:+.0f}) · {a.attraction_detail}")
        results.append(a)
    for analysis in results:
        analysis.warnings = sorted(set(analysis.warnings) | {"Vencimento ativo ausente: " + label for label in missing})
    return results



def _fmt_date_br(iso: str) -> str:
    try:
        return datetime.strptime(iso, "%Y-%m-%d").strftime("%d/%m/%Y")
    except Exception:
        return "N/A"


def _fk(v):
    if finite_number(v) is None:
        return "N/A"
    if abs(v) >= 1e6:
        return f"{v/1e6:.1f}M"
    if abs(v) >= 1e3:
        return f"{v/1e3:.0f}k"
    return f"{v:.0f}"


def _sc(label, value, sub="", color=""):
    cs = f'style="color:{color}"' if color else ""
    sh = f'<div class="st-sub">{sub}</div>' if sub else ""
    return f'<div class="st-card"><div class="st-label">{label}</div><div class="st-value" {cs}>{value}</div>{sh}</div>'


def _center_color(name):
    m = {"MP":"#B8720A","μOI":"#2E6BBF","μGEX":"#148A63","μDEX":"#8C5CC4","Spot":"#6B6960","Flip":"#B33530"}
    return m.get(name, "#6B6960")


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


def _position_section_html(a):
    from html import escape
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
            value = _fk(wall.get("value"))
            return f"K{strike} · OI {value} · {_fmt_pos(wall.get('distance_pct'), 2)}% do spot"
        value = _fmt_pos(wall.get("value"), 0)
        return f"K{strike} · {value}/1% · {_fmt_pos(wall.get('distance_pct'), 2)}% do spot"
    pin_fraction = pin.get("oi_fraction")
    gamma_share = pin.get("gross_gamma_share")
    band = "N/D"
    if finite_number(pin.get("band_lower")) is not None and finite_number(pin.get("band_upper")) is not None:
        band = f"R$ {_fmt_pos(pin.get('band_lower'), 2)}–{_fmt_pos(pin.get('band_upper'), 2)}"
    pin_status = str(pin.get("status_label") or "Indicador descritivo — não é probabilidade")
    cards = "".join([
        _sc("Parede por OI — Calls", wall_line("call", "oi"), "Maior OI do lado; não identifica participante"),
        _sc("Parede por exposição — Calls", wall_line("call", "exposure"), "Maior GEX bruto por strike; hipótese de inventário"),
        _sc("Parede por OI — Puts", wall_line("put", "oi"), "Maior OI do lado; não identifica participante"),
        _sc("Parede por exposição — Puts", wall_line("put", "exposure"), "Maior GEX bruto por strike; hipótese de inventário"),
        _sc("Pin risk — fração do OI (±1 intervalo)", _fmt_pos_pct(pin_fraction), f"Banda {band} · descritivo"),
        _sc("Pin risk — gamma bruto na banda", _fmt_pos_pct(gamma_share), f"Strike dominante K{_fmt_pos(pin.get('dominant_strike'), 2)} · dist. {_fmt_pos(pin.get('distance_to_dominant_strike'), 2)}"),
        _sc("Spread mediano", ("N/D" if finite_number(liq.get('spread_pct_median')) is None else f"{_fmt_pos(liq.get('spread_pct_median'), 2)}%"), f"OI cotado bilateral {_fmt_pos_pct(liq.get('quoted_oi_fraction'))} · unilaterais {liq.get('unilateral_count', 0)}"),
    ])
    persist = a.wall_persistence or {}
    def persist_line(key):
        item = persist.get(key) or {}
        if item.get("status") != "ok":
            return "N/D — " + str(item.get("reason") or "histórico insuficiente")
        speed = item.get("speed_brl_per_session")
        speed_txt = "N/D" if finite_number(speed) is None else f"{_fmt_pos(speed, 0)}/pregão"
        return (f"K{_fmt_pos(item.get('top_strike'), 2)} · {item.get('consecutive_sessions')} sessões · "
                f"velocidade {speed_txt} · dist. {_fmt_pos(item.get('distance_pct'), 2)}%")
    surprise = a.oi_surprise or {}
    if surprise.get("status") == "ok" and surprise.get("top"):
        top_items = surprise.get("top") or []
        sur_txt = "; ".join(
            f"{item.get('ticker')} ΔOI {_fmt_pos(item.get('delta_oi'), 0)} · score {_fmt_pos(item.get('score'), 2)}"
            for item in top_items
        )
        sur_note = f"{surprise.get('available')}/{surprise.get('total')} contratos com surpresa disponível"
    else:
        sur_txt = "N/D — janela curta de sessões comparáveis (mediana/MAD das 20 anteriores)"
        sur_note = "MAD zero ou histórico insuficiente mantém N/D"
    cards += "".join([
        _sc("Persistência parede OI calls", persist_line("call_oi"), "Sessões consecutivas no topo; reinicia em lacuna"),
        _sc("Persistência parede OI puts", persist_line("put_oi"), "Sessões consecutivas no topo; reinicia em lacuna"),
        _sc("Persistência exposição calls", persist_line("call_exposure"), "Velocidade em R$/pregão"),
        _sc("Persistência exposição puts", persist_line("put_exposure"), "Velocidade em R$/pregão"),
        _sc("Surpresa de ΔOI (mediana/MAD 20 sessões)", sur_txt, sur_note),
    ])
    return (
        '<div class="stat-section-title">Paredes, persistência, concentração próxima ao vencimento e liquidez</div>'
        f'<div class="stats-grid">{cards}</div>'
        f'<p class="note">Pin risk: {escape(str(pin_status))}. Paredes e surpresa não identificam participante.</p>'
    )


def build_card(a: FullAnalysis, idx: int) -> str:
    from html import escape
    active = " is-active" if idx == 0 else ""
    static_regime = "Indisponível" if finite_number(a.net_gex) is None else "Long Gamma" if a.net_gex > 0 else "Short Gamma" if a.net_gex < 0 else "Neutro"
    coverage = finite_number(a.model_iv_coverage)
    model_complete = coverage is not None and coverage >= 1 and a.model_regime not in ("Indisponível", "Expirado")
    model_regime = a.model_regime if model_complete else "Indisponível"
    flip_status = f"R$ {a.gex_flip:.2f}" if model_complete and a.gex_flip is not None else "Sem cruzamento" if model_complete else "Indisponível"
    roots_text = " · ".join(f"R$ {root:.2f}" for root in a.gex_flips) if model_complete and a.gex_flips else "Sem cruzamento" if model_complete else "Indisponível"
    model_html = '<div class="stat-section-title">Gamma estático e modelado</div><div class="stats-grid">' + ''.join([
        _sc("Regime GEX estático", static_regime, "Greeks observados no fechamento"),
        _sc("Regime GEX(S) modelado", model_regime, "IV e OI completos; motor por spot simulado"),
        _sc("Cobertura IV do modelo", f"{100 * coverage:.1f}%" if coverage is not None else "N/A", "OI com IV válida"),
        _sc("GEX Flip", flip_status, "Raiz de GEX(S) mais próxima do spot; na grade simulada"),
        _sc("Todas as raízes", roots_text, "Mudanças de sinal de GEX(S) na grade simulada"),
    ]) + '</div>'

    meta_payload = {
        "gex": a.gex_data, "dex": a.dex_data, "gex_flip": a.gex_flip,
        "gex_flips": a.gex_flips, "coverage": a.exposure_coverage,
        "model_iv_coverage": a.model_iv_coverage, "model_regime": model_regime,
        "static_regime": static_regime,
    }
    meta_json = json.dumps(meta_payload, allow_nan=False, default=float)

    if a.max_pain is None or a.mu_oi is None or a.net_gex is None or a.net_dex is None:
        return f'''<div class="exp-block exp-panel{active}" id="exp{idx}" data-exp-panel="{idx}">
          <div class="exp-top"><div><h2>{a.label}</h2>
            <span class="tag {'tw' if 'Semanal' in a.exp_type else 'tm'}">{a.exp_type}</span>
            <span class="tag tg">{a.dte} DTE</span><span class="tag tg">{_fmt_date_br(a.exp_date)}</span>
          </div></div>
          <p>Preço de menor desembolso: {_fk(a.max_pain)} · μOI: {_fk(a.mu_oi)} · GEX: {_fk(a.net_gex)} · DEX: {_fk(a.net_dex)}</p>
          <p>{" · ".join(a.warnings)}</p>
          <p class="note">Convergência e sentimento: N/A — cobertura insuficiente.</p>
          {model_html}
          <script type="application/json">{meta_json}</script>
        </div>'''

    cc = "#148A63" if a.convergence_score>=75 else "#5A8518" if a.convergence_score>=50 else "#B8720A" if a.convergence_score>=25 else "#B33530"
    sc_c = "#B33530" if a.sentiment=="Bearish" else "#148A63" if a.sentiment=="Bullish" else "#6B6960"
    ac = "#148A63" if a.attraction_coherent else "#B33530"

    chart_json = json.dumps({
        "strikes": a.strikes, "call_oi": a.call_oi, "put_oi": a.put_oi,
        "total_oi": a.total_oi_arr, "fit": a.normal_fit_y, "residuals": a.residuals,
        "gex": a.gex_data, "dex": a.dex_data, "mp_curve": a.mp_curve,
        "mp": a.max_pain, "spot": a.spot,
        "mu_oi": a.mu_oi, "mu_gex": a.mu_gex, "mu_dex": a.mu_dex,
        "mu_call": a.mu_oi_call, "mu_put": a.mu_oi_put,
        "gex_flip": a.gex_flip, "gex_flips": a.gex_flips,
        "model_iv_coverage": a.model_iv_coverage, "model_regime": model_regime,
        "static_regime": static_regime, "exposure_coverage": a.exposure_coverage,
    }, allow_nan=False, default=float)

    centers = [
        ("Spot", a.spot, "#6B6960", "Spot de referência do relatório."),
        ("MP", a.max_pain, "#B8720A", "Preço de menor desembolso: strike que minimiza a perda total ponderada pelo OI de calls e puts no vencimento."),
        ("μOI", a.mu_oi, "#2E6BBF", "Centro de massa do OI: média dos strikes ponderada pelo OI total (call + put) de cada strike."),
        ("μGEX", a.mu_gex, "#148A63", "Centro de gamma: média dos strikes ponderada pelo módulo do GEX líquido por strike (gamma × OI × spot² × 0,01)."),
        ("μDEX", a.mu_dex, "#8C5CC4", "Centro de delta: média dos strikes ponderada pelo módulo do DEX líquido por strike (delta × OI × spot)."),
    ]
    if a.gex_flip:
        centers.append(("Flip", a.gex_flip, "#B33530", "GEX Flip: raiz de GEX(S) modelado mais próxima do spot; depende de IV e OI completos."))

    all_vals = [c[1] for c in centers if c[1] > 0]
    cmin = min(all_vals) - 1 if all_vals else 170
    cmax = max(all_vals) + 1 if all_vals else 190
    crange = cmax - cmin if cmax > cmin else 1

    center_markers = ""
    center_cards = ""
    legend_items = ""
    for pos, (name, val, color, detail) in enumerate(centers):
        if val <= 0:
            continue
        pct = (val - cmin) / crange * 100
        pct = max(8, min(92, pct))
        row_cls = "cm-up" if pos % 2 == 0 else "cm-down"
        safe_detail = escape(detail, quote=True)
        aria = escape(f"{name} em R$ {val:.2f}. {detail}", quote=True)
        center_markers += f'''
          <button type="button" class="cm-mark {row_cls}" style="left:{pct:.1f}%"
                  data-center-detail="{safe_detail}" aria-label="{aria}" title="{aria}">
            <span class="cm-dot" style="background:{color}"></span>
            <span class="cm-label" style="color:{color}">{name}<br>R${val:.1f}</span>
          </button>'''
        center_cards += f'''
          <button type="button" class="center-card" data-center-detail="{safe_detail}" aria-label="{aria}">
            <span class="cc-dot" style="background:{color}"></span>
            <span class="cc-name">{name}</span>
            <strong class="cc-val" style="color:{color}">R$ {val:.2f}</strong>
            <span class="cc-weight">{escape(detail)}</span>
          </button>'''
        legend_items += f'<span style="color:{color}">● {name} R${val:.1f}</span>'

    if a.strikes and a.total_oi_arr:
        max_oi_idx = max(range(len(a.strikes)), key=lambda i: a.total_oi_arr[i])
        fallback_oi = (f"Maior OI em R$ {a.strikes[max_oi_idx]:g} "
                       f"({_fk(a.total_oi_arr[max_oi_idx])}); centros: MP R$ {a.max_pain:.0f}, "
                       f"μOI R$ {a.mu_oi:.2f}, μGEX R$ {a.mu_gex:.2f}, μDEX R$ {a.mu_dex:.2f}; "
                       f"R² do ajuste normal: {a.normal_r2:.4f}.")
    else:
        fallback_oi = (f"Centros: MP R$ {a.max_pain:.0f}, μOI R$ {a.mu_oi:.2f}, "
                       f"μGEX R$ {a.mu_gex:.2f}, μDEX R$ {a.mu_dex:.2f}.")
    top_gex_row = max((row for row in a.gex_data if row.get("net_gex") is not None),
                      key=lambda row: abs(row["net_gex"]), default=None)
    fallback_gex = (f"GEX líquido {_fk(a.net_gex)}; maior exposição em R$ {top_gex_row['strike']:g} "
                    f"({_fk(top_gex_row['net_gex'])})." if top_gex_row else f"GEX líquido {_fk(a.net_gex)}.")
    top_dex_row = max((row for row in a.dex_data if row.get("net_dex") is not None),
                      key=lambda row: abs(row["net_dex"]), default=None)
    fallback_dex = (f"DEX líquido {_fk(a.net_dex)}; maior exposição em R$ {top_dex_row['strike']:g} "
                    f"({_fk(top_dex_row['net_dex'])})." if top_dex_row else f"DEX líquido {_fk(a.net_dex)}.")
    min_loss = min((row["total_loss"] for row in a.mp_curve), default=None)
    fallback_mp = f"Mínimo de perda total em R$ {a.max_pain:.0f} ({_fk(min_loss)})."

    return f"""
    <div class="exp-block exp-panel{active}" id="exp{idx}" data-exp-panel="{idx}">
      <div class="exp-top">
        <div>
          <h2>{a.label}</h2>
          <span class="tag {'tw' if 'Semanal' in a.exp_type else 'tm'}">{a.exp_type}</span>
          <span class="tag tg">{a.dte} DTE</span>
          <span class="tag tg">{_fmt_date_br(a.exp_date)}</span>
        </div>
        <div class="pills">
          <div class="pill" style="--pc:{sc_c}">{a.sentiment} ({a.sentiment_score:+.0f})</div>
          <div class="pill" style="--pc:{cc}">{a.convergence_score:.0f}/100 pts</div>
          <div class="pill" style="--pc:{ac}">{'✓ Coerente' if a.attraction_coherent else '✗ Divergente'}</div>
        </div>
      </div>

      <div class="center-map-section">
        <div class="stat-section-title">Mapa gravitacional — centros sobrepostos na mesma escala de strikes</div>
        <div class="center-map" role="group" aria-label="Centros de massa na mesma escala de strikes">
          <div class="cm-track" aria-hidden="true"></div>
          {center_markers}
          <div class="cm-scale" aria-hidden="true"><span>R$ {cmin:.1f}</span><span>R$ {cmax:.1f}</span></div>
        </div>
        <div class="cm-legend">{legend_items}</div>
        <p class="cm-hint">Clique ou toque em um centro para ver a ponderação usada.</p>
        <div class="center-detail" aria-live="polite">Selecione um centro para ver como ele é ponderado.</div>
        <div class="center-cards">{center_cards}</div>
      </div>

      <div class="stat-section-title">Centros de massa</div>
      <div class="stats-grid">
        {_sc("Preço de menor desembolso (Max Pain)", f"R$ {a.max_pain:.0f}", "Minimiza a perda total ponderada por OI")}
        {_sc("μ OI (centro de massa)", f"R$ {a.mu_oi:.2f}", f"σ = R$ {a.sigma_oi:.2f}; ponderação: OI total", "#2E6BBF")}
        {_sc("μ GEX (centro de gamma)", f"R$ {a.mu_gex:.2f}", "Ponderação: |GEX líquido| por strike", "#148A63")}
        {_sc("μ DEX (centro de delta)", f"R$ {a.mu_dex:.2f}", "Ponderação: |DEX líquido| por strike", "#8C5CC4")}
        {_sc("Spot", f"R$ {a.spot:.2f}")}
      </div>

      {model_html}
      {_position_section_html(a)}

      <div class="stat-section-title">Convergência entre centros</div>
      <div class="stats-grid">
        {_sc("Convergência", f"{a.convergence_score:.0f}/100 pontos", a.convergence_label, cc)}
        {_sc("Spread máx.", f"R$ {a.max_spread:.1f}", a.convergence_detail)}
        {_sc("MP vs μOI", f"R$ {a.max_pain - a.mu_oi:+.2f}",
             "Alinhados" if abs(a.max_pain-a.mu_oi)<=1.5 else "Desalinhados")}
        {_sc("MP vs μGEX", f"R$ {a.max_pain - a.mu_gex:+.2f}",
             "Alinhados" if abs(a.max_pain-a.mu_gex)<=1.5 else "Desalinhados")}
        {_sc("μOI vs μGEX", f"R$ {a.mu_oi - a.mu_gex:+.2f}",
             "Alinhados" if abs(a.mu_oi-a.mu_gex)<=1.5 else "Desalinhados")}
      </div>

      <div class="stat-section-title">Sentimento descritivo e direção do Max Pain</div>
      <div class="stats-grid">
        {_sc("Sentimento", a.sentiment, a.sentiment_detail, sc_c)}
        {_sc("Direção MP", a.attraction_direction,
             f"MP {'acima' if a.max_pain>a.spot else 'abaixo'} do spot")}
        {_sc("Coerência", "Forças alinhadas ✓" if a.attraction_coherent else "Forças opostas ✗",
             a.attraction_detail, ac)}
        {_sc("μ Calls", f"R$ {a.mu_oi_call:.1f}",
             f"{(a.mu_oi_call-a.spot)/a.spot*100:+.1f}% do spot")}
        {_sc("μ Puts", f"R$ {a.mu_oi_put:.1f}",
             f"{(a.mu_oi_put-a.spot)/a.spot*100:+.1f}% do spot")}
      </div>

      <details class="guide-box">
        <summary>Distribuição estatística — skew, curtose, HHI, Gini, entropia e ajuste normal</summary>
        <div class="fold-body">
          <div class="stats-grid">
            {_sc("Skew", f"{a.skewness:+.3f}",
                 "Simétrica" if abs(a.skewness)<0.3 else "Cauda " + ("direita" if a.skewness>0 else "esquerda"))}
            {_sc("Curtose", f"{a.kurtosis:.2f}",
                 f"Excesso: {a.excess_kurtosis:+.2f}")}
            {_sc("HHI", f"{a.hhi:.4f}")}
            {_sc("Gini", f"{a.gini:.3f}")}
            {_sc("Entropia", f"{a.entropy:.2f} bits", f"Ratio: {a.entropy_ratio:.1%}")}
            {_sc("R² (Normal)", f"{a.normal_r2:.4f}",
                 "Bom ajuste" if a.normal_r2>=0.7 else "Ajuste fraco",
                 "#148A63" if a.normal_r2>=0.7 else "#B8720A" if a.normal_r2>=0.4 else "#B33530")}
            {_sc("OI ±1σ do MP", f"{a.pct_1std:.1f}%", "Normal: 68.3%")}
            {_sc("OI ±2σ do MP", f"{a.pct_2std:.1f}%", "Normal: 95.4%")}
          </div>
        </div>
      </details>

      <div class="charts-2col">
        <div class="ch-card"><h4>OI + ajuste normal + centros</h4>
          <div class="ch-wrap"><canvas id="oi_{idx}" aria-label="Distribuição de OI e centros de massa do vencimento {a.label}"></canvas></div>
          <div class="chart-fallback">{fallback_oi}</div></div>
        <div class="ch-card"><h4>GEX por strike</h4>
          <div class="ch-wrap"><canvas id="gex_{idx}" aria-label="GEX líquido por strike do vencimento {a.label}"></canvas></div>
          <div class="chart-fallback">{fallback_gex}</div></div>
      </div>
      <div class="charts-2col">
        <div class="ch-card"><h4>DEX por strike</h4>
          <div class="ch-wrap"><canvas id="dex_{idx}" aria-label="DEX líquido por strike do vencimento {a.label}"></canvas></div>
          <div class="chart-fallback">{fallback_dex}</div></div>
        <div class="ch-card"><h4>Curva de desembolso no vencimento</h4>
          <div class="ch-wrap"><canvas id="mp_{idx}" aria-label="Curva de perda total por strike do vencimento {a.label}"></canvas></div>
          <div class="chart-fallback">{fallback_mp}</div></div>
      </div>

      <script type="application/json">{meta_json}</script>
      <script>
      window.__gravInit = window.__gravInit || {{}};
      window.__gravDone = window.__gravDone || {{}};
      window.__gravCharts = window.__gravCharts || {{}};
      window.__gravInit[{idx}] = function() {{
        if (window.__gravDone[{idx}]) return;
        if (!window.Chart) {{ document.documentElement.classList.add('no-chart'); return; }}
        const D = {chart_json};
        function vline(ctx,xs,ys,val,arr,color,lbl){{
          const i=arr.reduce((a,v,j)=>Math.abs(v-val)<Math.abs(arr[a]-val)?j:a,0);
          const x=xs.getPixelForValue(i);
          ctx.save();ctx.strokeStyle=color;ctx.lineWidth=2;ctx.setLineDash([5,4]);
          ctx.beginPath();ctx.moveTo(x,ys.top);ctx.lineTo(x,ys.bottom);ctx.stroke();
          ctx.fillStyle=color;ctx.font="600 9px var(--mono)";ctx.textAlign='center';
          ctx.textBaseline='bottom';ctx.fillText(lbl,x,ys.top+8);ctx.restore();
        }}
        function yfmt(v){{
          const a=Math.abs(v);
          if(a>=1e6)return(v/1e6).toFixed(1)+'M';
          if(a>=1e3)return(v/1e3).toFixed(0)+'k';
          return Math.round(v);
        }}
        const tOpt={{font:{{size:9,family:'var(--mono)'}}}};
        const gOpt={{color:'rgba(128,128,128,0.14)'}};

        const oiChart = new Chart(document.getElementById('oi_{idx}'), {{
          type:'bar',
          data:{{labels:D.strikes,datasets:[
            {{label:'OI Total',data:D.total_oi,backgroundColor:'rgba(90,133,24,0.5)',
              borderColor:'rgba(90,133,24,0.8)',borderWidth:1,borderRadius:2,barPercentage:0.8,order:2}},
            {{label:'Normal Fit',data:D.fit,type:'line',borderColor:'#B8720A',
              borderWidth:2,pointRadius:0,tension:0.4,fill:false,order:1}}
          ]}},
          options:{{responsive:true,maintainAspectRatio:false,
            interaction:{{mode:'index',intersect:false}},
            plugins:{{legend:{{position:'top',labels:{{boxWidth:8,padding:10,font:{{size:9}}}}}}}},
            layout:{{padding:{{top:16}}}},
            scales:{{x:{{ticks:tOpt,grid:{{display:false}}}},y:{{ticks:{{callback:yfmt,...tOpt}},grid:gOpt}}}}
          }},
          plugins:[{{afterDraw(c){{
            const xs=c.scales.x,ys=c.scales.y,ctx=c.ctx;
            vline(ctx,xs,ys,D.mp,D.strikes,'#F5A623','MP');
            vline(ctx,xs,ys,D.mu_oi,D.strikes,'#4A9EFF','μOI');
            vline(ctx,xs,ys,D.mu_gex,D.strikes,'#2ECC71','μGEX');
            vline(ctx,xs,ys,D.mu_dex,D.strikes,'#BB86FC','μDEX');
            vline(ctx,xs,ys,D.spot,D.strikes,'#FF9500','SPOT');
          }}}}]
        }});

        const gexChart = new Chart(document.getElementById('gex_{idx}'), {{
          type:'bar',
          data:{{labels:D.gex.map(d=>d.strike),datasets:[
            {{label:'Net GEX',data:D.gex.map(d=>d.net_gex),
              backgroundColor:D.gex.map(d=>d.net_gex>=0?'rgba(20,138,99,0.6)':'rgba(179,53,48,0.55)'),
              borderRadius:2,barPercentage:0.85}}
          ]}},
          options:{{responsive:true,maintainAspectRatio:false,
            plugins:{{legend:{{display:false}}}},
            layout:{{padding:{{top:16}}}},
            scales:{{x:{{ticks:tOpt,grid:{{display:false}}}},y:{{ticks:{{callback:yfmt,...tOpt}},grid:gOpt}}}}
          }},
          plugins:[{{afterDraw(c){{
            const xs=c.scales.x,ys=c.scales.y,ctx=c.ctx;
            vline(ctx,xs,ys,D.mu_gex,D.gex.map(d=>d.strike),'#2ECC71','μGEX');
            if(D.gex_flip) vline(ctx,xs,ys,D.gex_flip,D.gex.map(d=>d.strike),'#FF6B6B','FLIP');
          }}}}]
        }});

        const dexChart = new Chart(document.getElementById('dex_{idx}'), {{
          type:'bar',
          data:{{labels:D.dex.map(d=>d.strike),datasets:[
            {{label:'Net DEX',data:D.dex.map(d=>d.net_dex),
              backgroundColor:D.dex.map(d=>d.net_dex>=0?'rgba(20,138,99,0.6)':'rgba(179,53,48,0.55)'),
              borderRadius:2,barPercentage:0.85}}
          ]}},
          options:{{responsive:true,maintainAspectRatio:false,
            plugins:{{legend:{{display:false}}}},
            layout:{{padding:{{top:16}}}},
            scales:{{x:{{ticks:tOpt,grid:{{display:false}}}},y:{{ticks:{{callback:yfmt,...tOpt}},grid:gOpt}}}}
          }},
          plugins:[{{afterDraw(c){{
            const xs=c.scales.x,ys=c.scales.y,ctx=c.ctx;
            vline(ctx,xs,ys,D.mu_dex,D.dex.map(d=>d.strike),'#BB86FC','μDEX');
          }}}}]
        }});

        const mpChart = new Chart(document.getElementById('mp_{idx}'), {{
          type:'line',
          data:{{labels:D.mp_curve.map(d=>d.strike),datasets:[
            {{label:'Perda total',data:D.mp_curve.map(d=>d.total_loss),borderColor:'#B8720A',
              backgroundColor:'rgba(184,114,10,0.1)',borderWidth:1.8,fill:true,tension:0.3,pointRadius:0}},
            {{label:'Call loss',data:D.mp_curve.map(d=>d.call_loss),borderColor:'#148A63',
              borderWidth:1,borderDash:[3,2],fill:false,tension:0.3,pointRadius:0}},
            {{label:'Put loss',data:D.mp_curve.map(d=>d.put_loss),borderColor:'#B33530',
              borderWidth:1,borderDash:[3,2],fill:false,tension:0.3,pointRadius:0}}
          ]}},
          options:{{responsive:true,maintainAspectRatio:false,
            interaction:{{mode:'index',intersect:false}},
            plugins:{{legend:{{position:'top',labels:{{boxWidth:8,padding:10,font:{{size:9}}}}}}}},
            scales:{{x:{{ticks:tOpt,grid:{{display:false}}}},y:{{ticks:{{callback:v=>(v/1e6).toFixed(1)+'M',...tOpt}},grid:gOpt}}}}
          }}
        }});
        window.__gravCharts[{idx}] = {{ oi: oiChart, gex: gexChart, dex: dexChart, mp: mpChart }};
        window.__gravDone[{idx}] = true;
      }};
      </script>
    </div>"""


def generate_html(results: list[FullAnalysis], ref: date) -> str:
    now = datetime.now().strftime("%d/%m/%Y %H:%M")
    ref_br = _fmt_date_br(ref.isoformat())
    spot = results[0].spot if results else 0

    tabs_html = ""
    rows_html = ""
    for i, a in enumerate(results):
        is_first = i == 0
        valid = a.max_pain is not None and a.net_gex is not None and a.net_dex is not None
        cc = "#148A63" if a.convergence_score>=75 else "#5A8518" if a.convergence_score>=50 else "#B8720A" if a.convergence_score>=25 else "#B33530"
        sc_c = "#B33530" if a.sentiment=="Bearish" else "#148A63" if a.sentiment=="Bullish" else "#6B6960"
        conv_txt = f"{a.convergence_score:.0f}/100 pts" if valid else "N/A"
        mp_txt = f"R$ {a.max_pain:.0f}" if a.max_pain is not None else "N/A"
        mu_txt = f"R$ {a.mu_oi:.2f}" if finite_number(a.mu_oi) is not None else "N/A"
        mug_txt = f"R$ {a.mu_gex:.2f}" if finite_number(a.mu_gex) is not None else "N/A"
        mud_txt = f"R$ {a.mu_dex:.2f}" if finite_number(a.mu_dex) is not None else "N/A"
        date_br = _fmt_date_br(a.exp_date)
        tabs_html += f"""
          <button type="button" class="exp-tab{' is-active' if is_first else ''}" role="tab"
                  id="tab-exp{i}" aria-controls="exp{i}" aria-selected="{'true' if is_first else 'false'}"
                  tabindex="{'0' if is_first else '-1'}" data-exp-tab="{i}">
            <span class="tab-label">{a.label}</span>
            <span class="tab-sub">{date_br} · {a.dte} DTE</span>
            <span class="tab-score" style="color:{cc}">{conv_txt} · <span style="color:{sc_c}">{a.sentiment}</span></span>
          </button>"""
        rows_html += f"""
          <tr>
            <td>{a.label}</td>
            <td>{date_br}</td>
            <td>{a.dte} DTE</td>
            <td>{mp_txt}</td>
            <td>{mu_txt}</td>
            <td>{mug_txt}</td>
            <td>{mud_txt}</td>
            <td>{_fk(a.net_gex)}</td>
            <td>{_fk(a.total_oi)}</td>
            <td>{conv_txt}</td>
            <td>{a.sentiment}</td>
          </tr>"""

    warnings = sorted({warning for analysis in results for warning in analysis.warnings})
    warning_html = f'<div class="warnings" role="status">{ " · ".join(warnings) }</div>' if warnings else ""
    cards = "\n".join(build_card(a, i) for i, a in enumerate(results))

    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>BOVA11 — Mapa Gravitacional</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Instrument+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.js"></script>
<script src="shared.js"></script>
<script>document.documentElement.classList.add('js');</script>
<style>
:root {{
  --bg:#FAFAF8;--bg2:#F2F1EE;--bg3:#E8E7E3;--card:#FFFFFF;
  --border:rgba(0,0,0,0.08);--border2:rgba(0,0,0,0.14);
  --t1:#1A1A18;--t2:#6B6960;--t3:#8A877F;
  --green:#148A63;--lime:#5A8518;--amber:#B8720A;--red:#B33530;--blue:#2E6BBF;--purple:#8C5CC4;
  --font:'Instrument Sans',system-ui,sans-serif;--mono:'JetBrains Mono',monospace;
}}
[data-theme="dark"] {{
  --bg:#0d1117;--bg2:#161b22;--bg3:#21262d;--card:#21262d;
  --border:rgba(255,255,255,0.1);--border2:rgba(255,255,255,0.16);
  --t1:#c9d1d9;--t2:#8b949e;--t3:#6e7681;
  --green:#3fb950;--lime:#7ee787;--amber:#d29922;--red:#f85149;--blue:#58a6ff;--purple:#bc8cff;
}}
*,*::before,*::after{{box-sizing:border-box;margin:0;padding:0}}
html{{scroll-behavior:smooth;max-width:100%;overflow-x:hidden}}
body{{background:var(--bg);color:var(--t1);font-family:var(--font);-webkit-font-smoothing:antialiased;max-width:100%;overflow-x:hidden}}
img,canvas{{max-width:100%}}
button{{font:inherit}}
button:focus-visible,a:focus-visible,summary:focus-visible{{outline:2px solid var(--blue);outline-offset:2px}}
.shell{{width:min(1200px,100%);margin:0 auto;padding:clamp(18px,4vw,48px) clamp(12px,4vw,28px) 72px}}

.hdr{{display:flex;justify-content:space-between;align-items:flex-end;margin-bottom:22px;
      border-bottom:1px solid var(--border);padding-bottom:20px;flex-wrap:wrap;gap:16px}}
.hdr h1{{font-size:clamp(22px,4vw,26px);font-weight:700;letter-spacing:-0.03em}}
.hdr h1 span{{color:var(--t3);font-weight:400;font-size:clamp(15px,3vw,18px)}}
.hdr .meta{{font-size:11px;color:var(--t3);font-family:var(--mono);text-align:right;line-height:1.7}}
.hdr .meta a{{color:var(--blue);text-decoration:none;display:inline-flex;align-items:center;min-height:44px}}

.summary-block{{background:var(--card);border:1px solid var(--border);border-radius:14px;padding:14px;margin-bottom:18px;min-width:0}}
.summary-title{{font-size:11px;font-weight:600;color:var(--t3);text-transform:uppercase;letter-spacing:0.06em;margin-bottom:10px}}
.table-wrap{{width:100%;max-width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch}}
table.summary-table{{width:100%;min-width:900px;border-collapse:collapse;font-size:11px}}
table.summary-table th{{text-align:left;color:var(--t3);font-weight:600;padding:8px 8px;border-bottom:1px solid var(--border);white-space:nowrap}}
table.summary-table td{{padding:8px 8px;border-bottom:1px solid var(--border);font-family:var(--mono);white-space:nowrap}}
table.summary-table tr:last-child td{{border-bottom:none}}

.exp-tabs{{display:flex;gap:8px;overflow-x:auto;padding-bottom:6px;scrollbar-width:thin}}
.exp-tab{{flex:1 0 auto;min-width:175px;min-height:64px;text-align:left;padding:9px 12px;border-radius:10px;
  background:var(--card);border:1px solid var(--border);cursor:pointer;color:var(--t1);
  display:flex;flex-direction:column;justify-content:center;gap:2px}}
.exp-tab:hover{{border-color:var(--border2);background:var(--bg2)}}
.exp-tab.is-active{{border-color:var(--blue);box-shadow:inset 0 0 0 1px var(--blue)}}
.tab-label{{font-size:12px;font-weight:600}}
.tab-sub{{font-size:10px;color:var(--t3);font-family:var(--mono)}}
.tab-score{{font-size:11px;font-weight:700;font-family:var(--mono)}}

.warnings{{margin-bottom:16px;padding:10px 12px;border:1px solid var(--amber);border-radius:8px;color:var(--t2);font-size:12px}}

.exp-panel{{min-width:0}}
html.js .exp-panel{{display:none}}
html.js .exp-panel.is-active{{display:block}}
.exp-block{{background:var(--card);border:1px solid var(--border);border-radius:16px;
            padding:clamp(14px,3vw,28px);margin-bottom:20px;min-width:0;
            animation:fadeUp 0.35s ease both}}
@keyframes fadeUp{{from{{opacity:0;transform:translateY(10px)}}to{{opacity:1;transform:translateY(0)}}}}
.exp-top{{display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:18px;flex-wrap:wrap;gap:12px}}
.exp-top h2{{font-size:clamp(17px,3vw,20px);font-weight:600;letter-spacing:-0.02em;margin-bottom:6px}}
.tag{{display:inline-block;font-size:10px;font-weight:600;font-family:var(--mono);
      padding:3px 8px;border-radius:5px;text-transform:uppercase;letter-spacing:0.04em}}
.tw{{background:rgba(46,107,191,0.1);color:var(--blue)}}
.tm{{background:rgba(20,138,99,0.1);color:var(--green)}}
.tg{{background:var(--bg3);color:var(--t2);margin-left:4px}}
.pills{{display:flex;gap:8px;align-items:center;flex-wrap:wrap}}
.pill{{font-size:11px;font-weight:600;font-family:var(--mono);padding:5px 10px;border-radius:16px;color:var(--pc);
       background:color-mix(in srgb,var(--pc) 8%,transparent);border:1px solid color-mix(in srgb,var(--pc) 20%,transparent)}}

.stat-section-title{{font-size:10px;font-weight:600;color:var(--t3);
                     text-transform:uppercase;letter-spacing:0.07em;margin:20px 0 8px}}
.stats-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(155px,100%),1fr));gap:8px;margin-bottom:4px}}
.st-card{{background:var(--bg2);border-radius:8px;padding:10px 12px;min-width:0}}
.st-label{{font-size:10px;color:var(--t3);text-transform:uppercase;letter-spacing:0.05em;font-weight:600;margin-bottom:4px}}
.st-value{{font-size:15px;font-weight:600;font-family:var(--mono);letter-spacing:-0.02em;line-height:1.3;overflow-wrap:anywhere}}
.st-sub{{font-size:10px;color:var(--t3);margin-top:3px;line-height:1.4}}

/* Interactive center map */
.center-map-section{{margin-bottom:8px;min-width:0}}
.center-map{{position:relative;height:96px;margin:8px 0 4px;overflow:hidden}}
.cm-track{{position:absolute;top:46px;left:0;right:0;height:3px;background:var(--bg3);border-radius:2px}}
.cm-mark{{position:absolute;background:transparent;border:0;cursor:pointer;padding:0;
          width:46px;height:48px;transform:translateX(-50%);display:flex;flex-direction:column;align-items:center}}
.cm-up{{top:0}}
.cm-down{{top:44px}}
.cm-dot{{width:10px;height:10px;border-radius:50%;box-shadow:0 0 0 3px var(--card);flex:0 0 auto}}
.cm-label{{font-size:8px;font-family:var(--mono);font-weight:600;text-align:center;line-height:1.15;white-space:nowrap}}
.cm-up .cm-label{{order:-1;margin-bottom:2px}}
.cm-down .cm-label{{margin-top:2px}}
.cm-scale{{position:absolute;left:0;right:0;bottom:0;display:flex;justify-content:space-between;font-size:9px;color:var(--t3);font-family:var(--mono)}}
.cm-legend{{display:flex;flex-wrap:wrap;gap:10px;font-size:10px;font-family:var(--mono);color:var(--t2)}}
.cm-hint{{font-size:11px;color:var(--t3);margin:8px 0 4px}}
.center-detail{{font-size:11px;color:var(--t2);line-height:1.5;background:var(--bg2);border-radius:8px;padding:8px 10px;margin-bottom:8px;min-height:44px}}
.center-cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(210px,100%),1fr));gap:8px}}
.center-card{{display:grid;grid-template-columns:auto auto 1fr;grid-template-rows:auto auto;gap:2px 6px;align-items:center;
  text-align:left;background:var(--bg2);border:1px solid var(--border);border-radius:8px;padding:8px 10px;
  min-height:44px;cursor:pointer;color:var(--t2)}}
.center-card:hover,.center-card:focus-visible{{border-color:var(--border2)}}
.cc-dot{{width:8px;height:8px;border-radius:50%;grid-row:1}}
.cc-name{{font-size:11px;font-weight:600;color:var(--t1);grid-row:1}}
.cc-val{{font-size:12px;font-family:var(--mono);text-align:right;grid-row:1}}
.cc-weight{{font-size:10px;color:var(--t3);line-height:1.35;grid-column:1 / -1;grid-row:2}}

.charts-2col{{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:12px;margin-top:16px}}
@media(max-width:750px){{.charts-2col{{grid-template-columns:minmax(0,1fr)}}}}
.ch-card{{background:var(--bg2);border-radius:10px;padding:14px;min-width:0}}
.ch-card h4{{font-size:10px;color:var(--t3);text-transform:uppercase;letter-spacing:0.05em;font-weight:600;margin-bottom:8px}}
.ch-wrap{{position:relative;height:230px}}
.ch-wrap canvas{{position:absolute;inset:0;width:100%!important;height:100%!important}}
.chart-fallback{{display:none;font-size:11px;color:var(--t2);line-height:1.55;padding-top:4px}}
.no-chart .chart-fallback{{display:block}}
.no-chart .ch-wrap{{height:auto;min-height:0}}
.no-chart .ch-wrap canvas{{display:none}}
.note{{font-size:11px;color:var(--t2);line-height:1.6}}

.guide-box{{margin:0 0 20px;border:1px solid var(--border);border-radius:12px;background:var(--card);overflow:hidden}}
.guide-box summary{{padding:12px 16px;min-height:44px;display:flex;align-items:center;cursor:pointer;font-size:13px;font-weight:600;
  color:var(--t2);list-style:none;user-select:none}}
.guide-box summary::-webkit-details-marker{{display:none}}
.guide-box[open] summary{{border-bottom:1px solid var(--border);color:var(--t1)}}
.guide-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(260px,100%),1fr));gap:1px;background:var(--border)}}
.fold-body{{padding:12px 14px}}
.gi{{background:var(--bg2);padding:12px 15px;font-size:12px;color:var(--t2);line-height:1.55}}
.gi b{{color:var(--t1);display:block;margin-bottom:3px}}

#theme-toggle{{position:fixed;top:12px;right:12px;z-index:999;min-width:44px;min-height:44px;background:var(--card);
  border:1px solid var(--border2);border-radius:8px;padding:8px 12px;cursor:pointer;
  font-size:16px;line-height:1;color:var(--t2);box-shadow:0 2px 8px rgba(0,0,0,0.12)}}
.footer{{text-align:center;padding:24px 0 0;margin-top:12px;border-top:1px solid var(--border);
         font-size:11px;color:var(--t3);line-height:1.8}}
</style>
</head>
<body>
<button id="theme-toggle" onclick="toggleTheme()" aria-label="Alternar tema claro e escuro" title="Alternar tema">◐</button>
<div class="shell">
  <div class="hdr">
    <div><h1>BOVA11 <span>Mapa gravitacional</span></h1>
      <div class="meta">Data-base: {ref_br} · Spot: R$ {spot:.2f}</div></div>
    <div class="meta"><a href="bova11_max_pain.html">← Max Pain Relevance</a><br>Gerado: {now}</div>
  </div>

  {warning_html}

  <div class="summary-block">
    <div class="summary-title">Vencimentos ativos — inventário comum em ordem de data</div>
    <div class="table-wrap">
      <table class="summary-table">
        <thead><tr><th>Vencimento</th><th>Data</th><th>Prazo</th><th>Menor desembolso</th><th>μOI</th><th>μGEX</th><th>μDEX</th><th>GEX líquido</th><th>OI total</th><th>Convergência</th><th>Sentimento</th></tr></thead>
        <tbody>{rows_html}</tbody>
      </table>
    </div>
  </div>

  <div class="summary-block">
    <div class="summary-title">Foco por vencimento</div>
    <div class="exp-tabs" role="tablist" aria-label="Selecionar vencimento em foco">{tabs_html}</div>
  </div>

  <details class="guide-box">
    <summary>📖 Como ler — centros de massa e convergência descritiva</summary>
    <div class="guide-grid">
      <div class="gi"><b>Preço de menor desembolso (Max Pain)</b>
        Strike que minimiza a soma dos valores intrínsecos de calls e puts ponderados pelo OI no vencimento. É um nível descritivo, não uma previsão de preço.</div>
      <div class="gi"><b>μOI — centro de massa do OI</b>
        Média dos strikes ponderada pelo OI total (call + put) de cada strike. Resume onde o posicionamento em contratos está concentrado.</div>
      <div class="gi"><b>μGEX — centro de gamma</b>
        Média dos strikes ponderada pelo módulo do GEX líquido por strike. Mostra onde a exposição de gamma observada é mais densa.</div>
      <div class="gi"><b>μDEX — centro de delta</b>
        Média dos strikes ponderada pelo módulo do DEX líquido por strike. Mostra onde a exposição direcional observada se concentra.</div>
      <div class="gi"><b>Convergência entre centros</b>
        Índice heurístico de 0 a 100 pontos baseado no spread entre MP, μOI, μGEX e μDEX. Não é probabilidade nem garantia de pinning. Toque nos centros do mapa para ver cada ponderação.</div>
      <div class="gi"><b>GEX Flip</b>
        Raiz de GEX(S) modelado mais próxima do spot, calculada com IV e OI completos. Havendo várias raízes, todas são listadas; o perfil depende da cobertura de IV.</div>
      <div class="gi"><b>Sentimento e coerência</b>
        Composto descritivo de skew, PCR, posição de μCalls/μPuts e sinal do DEX líquido. Alinhamento ou oposição ao Max Pain descreve o posicionamento observado, sem indicar direção futura.</div>
    </div>
  </details>

  {cards}

  <div class="footer">
    BOVA11 Mapa Gravitacional — MP · μOI · μGEX · μDEX · Convergência · Sentimento<br>
    Índice de convergência heurístico em pontos; não é probabilidade nem constitui recomendação de investimento.
  </div>
</div>
<script>
(function() {{
  const tabs = Array.from(document.querySelectorAll('[data-exp-tab]'));
  const panels = Array.from(document.querySelectorAll('[data-exp-panel]'));

  function activate(idx, focusTab) {{
    if (!panels.length) return;
    idx = Math.max(0, Math.min(panels.length - 1, idx));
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
    if (window.__gravInit && window.__gravInit[idx]) window.__gravInit[idx]();
    if (!window.Chart) document.documentElement.classList.add('no-chart');
    window.requestAnimationFrame(() => {{
      const charts = (window.__gravCharts || {{}})[idx];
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

  document.addEventListener('click', ev => {{
    const btn = ev.target.closest('[data-center-detail]');
    if (!btn) return;
    const panel = btn.closest('[data-exp-panel]');
    const box = panel ? panel.querySelector('.center-detail') : null;
    if (box) box.textContent = btn.getAttribute('data-center-detail') || '';
  }});

  if (!window.Chart) document.documentElement.classList.add('no-chart');
  if (window.Chart) {{
    Chart.defaults.color = 'var(--t3)';
    Chart.defaults.borderColor = 'rgba(128,128,128,0.12)';
    Chart.defaults.font.family = "'Instrument Sans',sans-serif";
    Chart.defaults.font.size = 10;
  }}
  activate(0, false);
}})();
</script>
</body>
</html>"""


# ═══════════════════════════════════════════════════════════════
# 7. MAIN
# ═══════════════════════════════════════════════════════════════

def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=".")
    ap.add_argument("--output", default="bova11_gravity_map.html")
    ap.add_argument("--ref-date", default="2026-03-24")
    ap.add_argument("--ref-tag", default="", help="Tag original do CSV (ex: 25posmar). Se vazio, deriva da data.")
    ap.add_argument("--spot", type=float, default=None, help="Spot price (optional, uses infer_spot if not provided)")
    args = ap.parse_args()

    data_dir = Path(args.data_dir)
    ref = datetime.strptime(args.ref_date, "%Y-%m-%d").date()
    meses_abbr = {1:"jan",2:"fev",3:"mar",4:"abr",5:"mai",6:"jun",
                  7:"jul",8:"ago",9:"set",10:"out",11:"nov",12:"dez"}
    ref_tag = args.ref_tag if args.ref_tag else f"{ref.day}{meses_abbr[ref.month]}"

    results = analyze_all(data_dir, ref, ref_tag, spot_override=args.spot)
    if not results:
        print("Nenhum arquivo encontrado."); sys.exit(1)

    html = generate_html(results, ref)
    Path(args.output).write_text(html, encoding="utf-8")
    print(f"\n✓ Dashboard salvo em: {Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
