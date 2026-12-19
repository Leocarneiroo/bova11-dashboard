#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BOVA11 Quant Institucional — Dashboard de Indicadores Quantitativos
====================================================================
Lê dados históricos do BOVA11 via yfinance e gera um HTML com:
  - Cards de resumo do último fechamento (RevL, MoM_Z, R_pct, Mode)
  - Gráfico histórico com 4 painéis interativos via Chart.js
  - Fonte, cobertura, data de referência e divergências de spots manuais

Regras de auditoria:
  - Toda a série é limitada à data de referência (--ref-date ISO), sem dados futuros.
  - Usa Close não ajustado (auto_adjust=False).
  - Datas sem IBOV não descartam o preço do ETF; apenas R_pct fica indisponível.
  - Divergências contra o histórico manual de spots são expostas, nunca substituídas.
  - --prices-output exporta atomicamente CSV UTF-8 `date,close` (ISO, ponto decimal).

Uso:
  python3 bova11_quant_institucional.py --ref-date 2026-12-16 \
      --spot-history-file history/bova11_spot_history.json \
      --prices-output /tmp/bova11_prices.csv
"""

import argparse
import csv
import html as html_lib
import json
import math
import os
import sys
import tempfile
from datetime import date, datetime, timedelta

try:
    import yfinance as yf
    import pandas as pd
    import numpy as np
except ImportError as e:
    yf = pd = np = None
    MARKET_IMPORT_ERROR = e
else:
    MARKET_IMPORT_ERROR = None

from bova11_shared import expiry_label_to_iso_nearest
import bova11_volatility_term as volatility_term
import bova11_implied_distribution as implied_distribution

_BASEDIR   = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(_BASEDIR, '..', 'output')
DEFAULT_DATA_DIR = os.path.join(_BASEDIR, '..', 'data')
DEFAULT_SKEW_HISTORY_V2 = os.path.join(_BASEDIR, '..', 'history', 'bova11_skew_history_v2.json')

TICKER = "BOVA11.SA"
BENCH  = "^BVSP"

SOURCE_LABEL = "Yahoo Finance (yfinance) · BOVA11.SA · Close não ajustado"
DIVERGENCE_TOLERANCE = 0.01


# ═══════════════════════════════════════════════════════════════════════════════
# DATAS / UTILITÁRIOS
# ═══════════════════════════════════════════════════════════════════════════════

def normalize_ref_date(ref_date=None):
    """Normaliza uma data de referência para datetime.date.

    Aceita None (hoje), datetime.date, datetime.datetime ou string ISO YYYY-MM-DD.
    """
    if ref_date is None:
        return date.today()
    if isinstance(ref_date, datetime):
        return ref_date.date()
    if isinstance(ref_date, date):
        return ref_date
    if isinstance(ref_date, str):
        value = ref_date.strip()
        if len(value) != 10:
            raise ValueError(f"Data de referência inválida (esperado YYYY-MM-DD): {ref_date!r}")
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ValueError(f"Data de referência inválida (esperado YYYY-MM-DD): {ref_date!r}")
    raise ValueError(f"Data de referência inválida: {ref_date!r}")


def _parse_iso_date_arg(value):
    try:
        parsed = normalize_ref_date(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc))
    if parsed.isoformat() != value.strip():
        raise argparse.ArgumentTypeError(f"Data de referência inválida (esperado YYYY-MM-DD): {value!r}")
    return parsed


def _format_br_date(value):
    if value is None:
        return "N/A"
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value[:10])
        except ValueError:
            return value
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    return str(value)


def _normalize_index(idx):
    idx = pd.to_datetime(idx)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    return idx.normalize()


def _limit_df_to_ref(df, ref_date=None):
    """Copia o DataFrame e mantém somente sessões até a data de referência."""
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return df
    work = df.copy()
    attrs = dict(getattr(df, "attrs", {}) or {})
    work.index = _normalize_index(work.index)
    if ref_date is not None:
        ref = normalize_ref_date(ref_date)
        work = work[work.index <= pd.Timestamp(ref)]
    elif attrs.get("ref_date"):
        try:
            ref = normalize_ref_date(attrs["ref_date"])
            work = work[work.index <= pd.Timestamp(ref)]
        except ValueError:
            pass
    work = work[~work.index.duplicated(keep="last")].sort_index()
    work.attrs.update(attrs)
    return work


def _safe_float(value):
    try:
        if value is None:
            return None
        number = float(value)
        if not math.isfinite(number):
            return None
        return number
    except (TypeError, ValueError):
        return None


def _fmt_indicator(value, fmt, unavailable="N/A"):
    number = _safe_float(value)
    if number is None:
        return unavailable
    return fmt.format(number)


# ═══════════════════════════════════════════════════════════════════════════════
# 1. DOWNLOAD DE DADOS
# ═══════════════════════════════════════════════════════════════════════════════

def _extract_yf_series(frame, field, ticker):
    if frame is None or not isinstance(frame, pd.DataFrame) or frame.empty:
        return None
    columns = frame.columns
    if isinstance(columns, pd.MultiIndex):
        candidates = [(field, ticker), (ticker, field)]
        for candidate in candidates:
            if candidate in columns:
                return pd.to_numeric(frame[candidate], errors="coerce")
        lowered = {tuple(str(part).lower() for part in col): col for col in columns}
        for candidate in ((field, ticker), (ticker, field)):
            key = tuple(part.lower() for part in candidate)
            if key in lowered:
                return pd.to_numeric(frame[lowered[key]], errors="coerce")
        return None
    if field in columns:
        series = frame[field]
        if isinstance(series, pd.DataFrame):
            series = series.iloc[:, 0]
        return pd.to_numeric(series, errors="coerce")
    return None


def _call_yf_download(ticker, start, end_dt):
    kwargs = {
        "start": start,
        "end": end_dt,
        "progress": False,
        "auto_adjust": False,
        "actions": False,
    }
    last_error = None
    variants = [
        kwargs,
        {k: v for k, v in kwargs.items() if k != "actions"},
        {"start": start, "end": end_dt, "progress": False, "auto_adjust": False},
    ]
    for variant in variants:
        try:
            return yf.download(ticker, **variant)
        except TypeError as exc:
            last_error = exc
            continue
    if last_error is not None:
        raise last_error
    return pd.DataFrame()


def download_data(ref_date=None):
    """Baixa BOVA11 e IBOV até a data de referência (inclusive), sem dados futuros.

    O preço usado é o Close não ajustado. Linhas do ETF são preservadas mesmo
    quando o IBOV não tem fechamento na mesma data; R_pct fica indisponível ali.
    """
    ref = normalize_ref_date(ref_date)
    if MARKET_IMPORT_ERROR is not None:
        print(f"  ⚠️ Dependência faltando: {MARKET_IMPORT_ERROR}")
        print("     Execute: pip3 install yfinance pandas numpy")
        return None

    start = ref - timedelta(days=1095)  # 3 anos
    end_dt = ref + timedelta(days=1)    # yfinance usa end exclusivo

    print(f"  📡 Baixando {TICKER} e IBOV ({start} → {ref})...")

    bova = pd.DataFrame()
    ibov = pd.DataFrame()
    for attempt in range(3):
        had_error = False
        try:
            bova = _call_yf_download(TICKER, start, end_dt)
        except Exception:
            bova = pd.DataFrame()
            had_error = True
        try:
            ibov = _call_yf_download(BENCH, start, end_dt)
        except Exception:
            ibov = pd.DataFrame()
            had_error = True
        if isinstance(bova, pd.DataFrame) and not bova.empty:
            break
        if attempt < 2 and had_error:
            import time
            time.sleep(2)

    if not isinstance(bova, pd.DataFrame) or bova.empty:
        print("  ⚠️ Falha ao baixar dados do BOVA11. Gerando dashboard em modo degradado.")
        return pd.DataFrame()

    close = _extract_yf_series(bova, "Close", TICKER)
    if close is None or close.dropna().empty:
        print("  ⚠️ Resposta do BOVA11 sem coluna Close. Gerando dashboard em modo degradado.")
        return pd.DataFrame()

    high = _extract_yf_series(bova, "High", TICKER)
    low = _extract_yf_series(bova, "Low", TICKER)

    bova_df = pd.DataFrame({"Close": close})
    bova_df.index = _normalize_index(bova_df.index)
    bova_df = bova_df[~bova_df.index.duplicated(keep="last")].sort_index()

    def _aligned(series):
        if series is None:
            return None
        aligned = pd.Series(
            pd.to_numeric(series, errors="coerce").values,
            index=_normalize_index(series.index),
        )
        aligned = aligned.sort_index()
        aligned = aligned[~aligned.index.duplicated(keep="last")]
        return aligned.reindex(bova_df.index)

    high_aligned = _aligned(high)
    low_aligned = _aligned(low)
    bova_df["High"] = (high_aligned if high_aligned is not None else bova_df["Close"])
    bova_df["Low"] = (low_aligned if low_aligned is not None else bova_df["Close"])
    bova_df["High"] = pd.to_numeric(bova_df["High"], errors="coerce").fillna(bova_df["Close"])
    bova_df["Low"] = pd.to_numeric(bova_df["Low"], errors="coerce").fillna(bova_df["Close"])

    ibov_series = _extract_yf_series(ibov, "Close", BENCH)
    if ibov_series is not None:
        ibov_series = pd.Series(
            pd.to_numeric(ibov_series, errors="coerce").values,
            index=_normalize_index(ibov_series.index),
        )
        ibov_series = ibov_series.sort_index()
        ibov_series = ibov_series[~ibov_series.index.duplicated(keep="last")]
        # Também descarta IBOV posterior a D antes de avaliar defasagem.
        ibov_series = ibov_series[ibov_series.index <= pd.Timestamp(ref)]
        bova_df["IBOV_Close"] = ibov_series.reindex(bova_df.index)
    else:
        bova_df["IBOV_Close"] = np.nan

    # Limita à referência ANTES de qualquer cálculo ou exportação.
    bova_df = _limit_df_to_ref(bova_df, ref)
    bova_df = bova_df.dropna(subset=["Close"])
    if bova_df.empty:
        print("  ⚠️ Nenhum preço do BOVA11 disponível até a data de referência.")
        return pd.DataFrame()

    source_warning = None
    if ibov_series is None or ibov_series.dropna().empty:
        source_warning = "IBOV (^BVSP) indisponível na fonte; força relativa fica N/A."
    else:
        ibov_valid = ibov_series.dropna()
        if not ibov_valid.empty:
            ibov_last = ibov_valid.index.max().date()
            bova_last = bova_df.index.max().date()
            if bova_last < ibov_last:
                source_warning = (
                    f"Yahoo Finance: BOVA11 até {bova_last:%d/%m/%Y}; "
                    f"IBOV até {ibov_last:%d/%m/%Y}."
                )

    bova_df.attrs["source_warning"] = source_warning
    bova_df.attrs["source"] = SOURCE_LABEL
    bova_df.attrs["ref_date"] = ref.isoformat()
    print(f"  ✅ {len(bova_df)} pregões do BOVA11 carregados (até {ref.isoformat()}).")
    return bova_df


# ═══════════════════════════════════════════════════════════════════════════════
# 2. CÁLCULO DOS INDICADORES
# ═══════════════════════════════════════════════════════════════════════════════

def calcular_indicadores(df, ref_date=None):
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return df

    work = _limit_df_to_ref(df, ref_date)
    attrs = dict(work.attrs)
    if work.empty:
        work.attrs.update(attrs)
        return work

    close = pd.to_numeric(work["Close"], errors="coerce")
    if "High" in work.columns:
        high = pd.to_numeric(work["High"], errors="coerce")
    else:
        high = close
    if "Low" in work.columns:
        low = pd.to_numeric(work["Low"], errors="coerce")
    else:
        low = close
    high = high.fillna(close)
    low = low.fillna(close)

    work["Close"] = close
    work["High"] = high
    work["Low"] = low
    if "IBOV_Close" in work.columns:
        ibov_close = pd.to_numeric(work["IBOV_Close"], errors="coerce")
    else:
        ibov_close = pd.Series(np.nan, index=work.index)
    work["IBOV_Close"] = ibov_close

    # ATR14 / ATR20
    prev_close = work["Close"].shift(1)
    tr = pd.concat([
        work["High"] - work["Low"],
        (work["High"] - prev_close).abs(),
        (work["Low"]  - prev_close).abs(),
    ], axis=1).max(axis=1)
    work["ATR14"] = tr.rolling(14, min_periods=14).mean()
    work["ATR20"] = tr.rolling(20, min_periods=20).mean()

    # RevL — Regressão linear 60d - 0.5 * ATR14
    def rolling_reg_last(y):
        n = len(y)
        x = np.arange(n)
        slope, intercept = np.polyfit(x, y, 1)
        return intercept + slope * (n - 1)

    work["Reg60"] = work["Close"].rolling(60, min_periods=60).apply(rolling_reg_last, raw=True)
    work["RevL"]  = work["Reg60"] - 0.5 * work["ATR14"]

    # MoM_Z — Momentum Z-Score
    work["MoM_raw"]     = work["Close"] / work["Close"].shift(20) - 1
    work["MoM_mean_60"] = work["MoM_raw"].rolling(60, min_periods=40).mean()
    work["MoM_std_60"]  = work["MoM_raw"].rolling(60, min_periods=40).std()
    work["MoM_Z"]       = (work["MoM_raw"] - work["MoM_mean_60"]) / work["MoM_std_60"]
    work["MoM_Z"] = work["MoM_Z"].replace([np.inf, -np.inf], np.nan)

    # R_pct — Força Relativa vs IBOV (percentil 252d)
    ret_bova = work["Close"]      / work["Close"].shift(20) - 1
    ret_ibov = work["IBOV_Close"] / work["IBOV_Close"].shift(20) - 1
    work["R_raw"] = ret_bova - ret_ibov

    def rolling_percentile_last(values):
        arr = np.array(values, dtype=float)
        if np.isnan(arr[-1]):
            return np.nan
        valid = arr[~np.isnan(arr)]
        if not len(valid):
            return np.nan
        return 100 * np.mean(valid <= arr[-1])

    work["R_pct"] = work["R_raw"].rolling(252, min_periods=80).apply(rolling_percentile_last, raw=True)
    work.loc[work["R_raw"].isna(), "R_pct"] = np.nan

    # EMA50 / EMA200 → Trend
    work["EMA50"]  = work["Close"].ewm(span=50,  adjust=False).mean()
    work["EMA200"] = work["Close"].ewm(span=200, adjust=False).mean()
    trend_known = work["EMA50"].notna() & work["EMA200"].notna()
    work["Trend"] = np.where(
        ~trend_known,
        None,
        np.where(work["EMA50"] > work["EMA200"], "Bull", "Bear"),
    )

    # VolRegime
    work["ATR20_mean_1y"] = work["ATR20"].rolling(252, min_periods=80).mean()
    vol_known = work["ATR20"].notna() & work["ATR20_mean_1y"].notna()
    work["VolRegime"] = np.where(
        ~vol_known,
        None,
        np.where(work["ATR20"] > work["ATR20_mean_1y"], "HighVol", "LowVol"),
    )

    # Mode
    def mode_row(row):
        if pd.isna(row["RevL"]) or pd.isna(row["MoM_Z"]):
            return None
        if row["Close"] > row["RevL"] and row["MoM_Z"] > 0:
            return "Verde"
        elif row["Close"] > row["RevL"] and row["MoM_Z"] <= 0:
            return "Verde Claro"
        elif row["Close"] <= row["RevL"] and row["MoM_Z"] <= 0:
            return "Vermelho"
        else:
            return "Rosa"

    work["Mode"] = work.apply(mode_row, axis=1)
    work.attrs.update(attrs)
    return work


# ═══════════════════════════════════════════════════════════════════════════════
# 3. DIVERGÊNCIAS DE SPOTS MANUAIS (SEM SUBSTITUIÇÃO)
# ═══════════════════════════════════════════════════════════════════════════════

def load_spot_history_file(path):
    """Lê o histórico manual de spots; retorna (dict, aviso)."""
    if not path:
        return {}, None
    if not os.path.exists(path):
        return {}, f"Arquivo de histórico manual não encontrado: {os.path.basename(path)}"
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except Exception as exc:
        return {}, f"Falha ao ler histórico manual: {exc}"
    if not isinstance(payload, dict):
        return {}, "Formato inválido no histórico manual (esperado objeto JSON por data)."
    return payload, None


def build_spot_report(df, spot_history_path=None, ref_date=None, tolerance=DIVERGENCE_TOLERANCE):
    """Compara spots manuais com o Close Quant até D, sem modificar a série.

    Registros futuros (> ref_date) são ignorados por completo para que dados
    posteriores não alterem a saída histórica.
    """
    ref = normalize_ref_date(ref_date if ref_date is not None else (df.attrs.get("ref_date") if df is not None else None))
    report = {
        "path": os.path.basename(spot_history_path) if spot_history_path else None,
        "warning": None,
        "tolerance": float(tolerance),
        "manual_in_range": 0,
        "compared": 0,
        "concordant": 0,
        "unmatched": [],
        "divergences": [],
        "divergence_count": 0,
    }
    if not spot_history_path:
        return report

    history, warning = load_spot_history_file(spot_history_path)
    if warning:
        report["warning"] = warning
        if not history:
            return report

    closes = {}
    if df is not None and isinstance(df, pd.DataFrame) and not df.empty and "Close" in df.columns:
        capped = _limit_df_to_ref(df, ref)
        for ts, value in pd.to_numeric(capped["Close"], errors="coerce").dropna().items():
            number = _safe_float(value)
            if number is not None and number > 0:
                closes[ts.date().isoformat()] = number

    records = []
    for key, rec in history.items():
        if not isinstance(rec, dict):
            continue
        raw_date = rec.get("date", key)
        try:
            rec_date = normalize_ref_date(str(raw_date))
        except ValueError:
            continue
        if rec_date > ref:
            continue  # sem dados futuros
        spot = _safe_float(rec.get("spot"))
        if spot is None or spot <= 0:
            continue
        records.append((rec_date, spot, rec))

    records.sort(key=lambda item: item[0])
    report["manual_in_range"] = len(records)

    for rec_date, spot, rec in records:
        iso = rec_date.isoformat()
        quant_close = closes.get(iso)
        if quant_close is None:
            report["unmatched"].append({
                "date": iso,
                "spot": spot,
                "source": rec.get("source", "manual"),
                "tag": rec.get("tag", ""),
                "timestamp": rec.get("timestamp", ""),
            })
            continue
        report["compared"] += 1
        diff = spot - quant_close
        abs_diff = abs(diff)
        if abs_diff >= tolerance - 1e-9:
            report["divergences"].append({
                "date": iso,
                "manual_spot": spot,
                "quant_close": quant_close,
                "diff": diff,
                "abs_diff": abs_diff,
                "diff_pct": (diff / quant_close * 100.0) if quant_close else None,
                "source": rec.get("source", "manual"),
                "tag": rec.get("tag", ""),
                "timestamp": rec.get("timestamp", ""),
            })
        else:
            report["concordant"] += 1

    report["divergence_count"] = len(report["divergences"])
    return report


# ═══════════════════════════════════════════════════════════════════════════════
# 4. EXPORTAÇÃO CSV DE PREÇOS (ATÔMICA)
# ═══════════════════════════════════════════════════════════════════════════════

def build_prices_rows(df, ref_date=None):
    """Retorna linhas (date ISO, close decimal com ponto) do ETF até D.

    Usa somente o Close não ajustado do BOVA11; não depende do IBOV.
    """
    if df is None or not isinstance(df, pd.DataFrame) or df.empty or "Close" not in df.columns:
        return []
    capped = _limit_df_to_ref(df, ref_date)
    if capped is None or capped.empty:
        return []
    rows = []
    for ts, value in pd.to_numeric(capped["Close"], errors="coerce").dropna().items():
        number = _safe_float(value)
        if number is None or number <= 0:
            continue
        rows.append((ts.date().isoformat(), f"{number:.2f}"))
    rows.sort(key=lambda item: item[0])
    return rows


def write_prices_csv_atomic(path, rows):
    """Escreve `date,close` em UTF-8 de forma atômica (temp + os.replace)."""
    target = os.path.abspath(path)
    directory = os.path.dirname(target) or "."
    os.makedirs(directory, exist_ok=True)
    prefix = "." + (os.path.basename(target) or "prices") + "."
    fd, temp_path = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(["date", "close"])
            for row_date, close in rows:
                writer.writerow([row_date, close])
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, target)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    return target


def _write_text_atomic(path, content):
    target = os.path.abspath(path)
    directory = os.path.dirname(target) or "."
    os.makedirs(directory, exist_ok=True)
    prefix = "." + (os.path.basename(target) or "page") + "."
    fd, temp_path = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, target)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    return target


# ═══════════════════════════════════════════════════════════════════════════════
# 5. GERAR HTML
# ═══════════════════════════════════════════════════════════════════════════════

MODE_CSS = {
    "Verde":       ("#1a7f37", "#3fb950"),
    "Verde Claro": ("#1f883d", "#7ee787"),
    "Vermelho":    ("#cf222e", "#f85149"),
    "Rosa":        ("#cf222e", "#ff9999"),
}

_BASE_CSS = """
        :root {
            --bg: #ffffff; --bg2: #f6f8fa; --bg3: #eaeef2;
            --text: #1f2328; --text2: #57606a;
            --border: #d0d7de;
            --grn: #1a7f37; --red: #cf222e; --blu: #0969da;
            --yel: #9a6700; --pur: #8250df;
        }
        [data-theme="dark"] {
            --bg: #0d1117; --bg2: #161b22; --bg3: #21262d;
            --text: #c9d1d9; --text2: #8b949e;
            --border: #30363d;
            --grn: #3fb950; --red: #f85149; --blu: #58a6ff;
            --yel: #d29922; --pur: #bc8cff;
        }
        * { margin: 0; padding: 0; box-sizing: border-box; }
        html, body { max-width: 100%; overflow-x: hidden; }
        body {
            background: var(--bg); color: var(--text);
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            padding: 20px; line-height: 1.45;
        }
        .page { max-width: 1080px; margin: 0 auto; min-width: 0; }
        .top { display: flex; flex-wrap: wrap; gap: 10px; align-items: flex-start; padding-right: 56px; }
        .top-main { min-width: 0; flex: 1 1 260px; }
        h1 { font-size: 1.35rem; margin-bottom: 6px; overflow-wrap: anywhere; }
        h2 { font-size: 1rem; margin-bottom: 8px; }
        .subtitle { font-size: 0.85rem; color: var(--text2); overflow-wrap: anywhere; }
        .badges { display: flex; flex-wrap: wrap; gap: 6px; margin: 12px 0 4px; }
        .badge {
            display: inline-block; max-width: 100%; padding: 4px 9px;
            border: 1px solid var(--border); border-radius: 999px;
            background: var(--bg2); color: var(--text2); font-size: 0.75rem;
            overflow-wrap: anywhere;
        }
        .note {
            margin-top: 10px; padding: 10px 12px; border-radius: 8px;
            border: 1px solid var(--border); background: var(--bg2);
            color: var(--text2); font-size: 0.82rem; overflow-wrap: anywhere;
        }
        .note.warn { border-color: var(--yel); color: var(--yel); }
        .cards {
            display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
            gap: 12px; margin: 20px 0 22px;
        }
        .card {
            background: var(--bg2); border: 1px solid var(--border);
            border-radius: 10px; padding: 14px 16px; min-width: 0;
        }
        .card-label { font-size: 0.72rem; color: var(--text2); text-transform: uppercase; letter-spacing: .06em; margin-bottom: 6px; }
        .card-value { font-size: 1.3rem; font-weight: 700; overflow-wrap: anywhere; }
        .card-sub { font-size: 0.76rem; color: var(--text2); margin-top: 4px; overflow-wrap: anywhere; }
        .section {
            background: var(--bg2); border: 1px solid var(--border);
            border-radius: 10px; padding: 16px; margin-bottom: 16px; min-width: 0;
        }
        .section-head { display: flex; flex-wrap: wrap; gap: 8px; justify-content: space-between; align-items: center; margin-bottom: 10px; }
        .section-meta { font-size: 0.78rem; color: var(--text2); overflow-wrap: anywhere; }
        .table-wrap {
            width: 100%; max-width: 100%; overflow-x: auto;
            -webkit-overflow-scrolling: touch; border: 1px solid var(--border); border-radius: 8px;
        }
        table { width: 100%; border-collapse: collapse; font-size: 0.8rem; min-width: 640px; }
        th, td { padding: 7px 9px; text-align: left; border-bottom: 1px solid var(--border); white-space: nowrap; }
        th { color: var(--text2); font-weight: 600; background: var(--bg3); }
        tr:last-child td { border-bottom: 0; }
        .toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 12px; }
        .zoom-btn {
            min-width: 44px; min-height: 44px; padding: 8px 12px;
            border: 1px solid var(--border); border-radius: 8px;
            background: var(--bg2); color: var(--text); cursor: pointer;
            font-size: 0.82rem; line-height: 1.1; touch-action: manipulation;
        }
        .zoom-btn:hover, .zoom-btn:focus-visible { border-color: var(--blu); color: var(--blu); outline: none; }
        .toolbar-status { font-size: 0.78rem; color: var(--text2); margin-left: 2px; }
        .chart-block {
            background: var(--bg2); border: 1px solid var(--border);
            border-radius: 10px; padding: 16px; margin-bottom: 16px; min-width: 0;
        }
        .chart-title { font-size: 0.82rem; color: var(--text2); text-transform: uppercase; letter-spacing: .06em; margin-bottom: 8px; display: flex; flex-wrap: wrap; gap: 6px; justify-content: space-between; align-items: center; }
        .chart-title span { font-size: 0.72rem; color: var(--text2); }
        .chart-wrap { position: relative; width: 100%; max-width: 100%; height: 280px; min-width: 0; }
        .chart-wrap.sm { height: 150px; }
        .chart-wrap.md { height: 190px; }
        .chart-wrap canvas { display: block; width: 100% !important; max-width: 100% !important; height: 100% !important; }
        .chart-fallback { margin-top: 12px; }
        .chart-fallback ul { margin: 8px 0 0 18px; font-size: 0.84rem; color: var(--text2); }
        .chart-fallback li { margin-bottom: 4px; overflow-wrap: anywhere; }
        #theme-toggle {
            position: fixed; top: 12px; right: 12px; z-index: 9999;
            min-width: 44px; min-height: 44px; width: 44px; height: 44px;
            background: var(--bg2); border: 1px solid var(--border); color: var(--text);
            border-radius: 10px; cursor: pointer; font-size: 1rem; line-height: 1;
        }
        #theme-toggle:focus-visible { outline: 2px solid var(--blu); outline-offset: 2px; }
        @media (max-width: 640px) {
            body { padding: 12px; }
            .top { padding-right: 52px; }
            h1 { font-size: 1.12rem; }
            .cards { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
            .card { padding: 11px 12px; }
            .card-value { font-size: 1.05rem; }
            .section, .chart-block { padding: 12px; }
            .chart-wrap { height: 220px; }
            .chart-wrap.sm { height: 135px; }
            .chart-wrap.md { height: 165px; }
            .zoom-btn { padding: 8px 10px; font-size: 0.78rem; }
        }
        @media (max-width: 360px) {
            .cards { grid-template-columns: minmax(0, 1fr); }
            .top { padding-right: 48px; }
        }
"""


def _render_spot_section(spot_report):
    if not spot_report or not spot_report.get("path"):
        return """
    <section class="section" id="divergences" data-divergence-count="0">
        <div class="section-head">
            <h2>Divergências entre fontes de preço</h2>
            <span class="section-meta">Histórico manual de spots não informado</span>
        </div>
        <p class="section-meta">A série Quant usa somente o Close não ajustado do Yahoo Finance. Nenhum spot manual foi substituído.</p>
    </section>"""

    report = spot_report
    meta = (
        f"Arquivo: {html_lib.escape(str(report.get('path') or ''))} · "
        f"{report.get('manual_in_range', 0)} registros até D · "
        f"{report.get('compared', 0)} comparados · "
        f"{report.get('divergence_count', 0)} divergências ≥ R$ {report.get('tolerance', DIVERGENCE_TOLERANCE):.2f} · "
        f"{len(report.get('unmatched', []))} sem preço Quant"
    )
    parts = [f"""
    <section class="section" id="divergences" data-divergence-count="{report.get('divergence_count', 0)}">
        <div class="section-head">
            <h2>Divergências entre fontes de preço</h2>
            <span class="section-meta">{meta}</span>
        </div>
        <p class="section-meta">O spot manual e o Close Quant são preservados lado a lado; a série Quant não é substituída.</p>"""]

    warning = report.get("warning")
    if warning:
        parts.append(f'<div class="note warn">{html_lib.escape(str(warning))}</div>')

    divergences = report.get("divergences", [])
    if divergences:
        parts.append("""
        <div class="table-wrap" style="margin-top:10px;">
            <table>
                <thead><tr>
                    <th>Data</th><th>Spot manual (R$)</th><th>Close Quant (R$)</th>
                    <th>Diferença (R$)</th><th>Diferença (%)</th><th>Fonte manual</th>
                    <th>Coleta manual</th><th>Resolução</th>
                </tr></thead>
                <tbody>""")
        for row in divergences:
            try:
                diff_txt = f"{float(row['diff']):+.2f}"
            except Exception:
                diff_txt = "N/A"
            try:
                pct_txt = f"{float(row['diff_pct']):+.2f}%"
            except Exception:
                pct_txt = "N/A"
            source_bits = [str(row.get("source") or "manual")]
            if row.get("tag"):
                source_bits.append(f"tag {row.get('tag')}")
            parts.append(
                "<tr>"
                f"<td>{html_lib.escape(_format_br_date(row.get('date')))} <span class=\"section-meta\">({html_lib.escape(str(row.get('date', '')))})</span></td>"
                f"<td>{float(row.get('manual_spot', 0.0)):.2f}</td>"
                f"<td>{float(row.get('quant_close', 0.0)):.2f}</td>"
                f"<td>{html_lib.escape(diff_txt)}</td>"
                f"<td>{html_lib.escape(pct_txt)}</td>"
                f"<td>{html_lib.escape(' · '.join(source_bits))}</td>"
                f"<td>{html_lib.escape(str(row.get('timestamp') or 'não informado'))}</td>"
                "<td>Preservado (não substituído)</td>"
                "</tr>"
            )
        parts.append("</tbody></table></div>")
    else:
        parts.append('<div class="note">Nenhuma divergência acima do limiar no intervalo até D.</div>')

    unmatched = report.get("unmatched", [])
    if unmatched:
        parts.append("""
        <div class="table-wrap" style="margin-top:10px;">
            <table>
                <thead><tr><th>Data sem Close Quant</th><th>Spot manual (R$)</th><th>Fonte manual</th></tr></thead>
                <tbody>""")
        for row in unmatched:
            parts.append(
                "<tr>"
                f"<td>{html_lib.escape(_format_br_date(row.get('date')))} ({html_lib.escape(str(row.get('date', '')))})</td>"
                f"<td>{float(row.get('spot', 0.0)):.2f}</td>"
                f"<td>{html_lib.escape(str(row.get('source') or 'manual'))}</td>"
                "</tr>"
            )
        parts.append("</tbody></table></div>")

    parts.append("\n    </section>")
    return "".join(parts)


def gerar_html_sem_dados(mensagem, ref_date=None):
    ref = normalize_ref_date(ref_date) if ref_date is not None else None
    ref_badge = f"Data de referência: {html_lib.escape(ref.isoformat())}" if ref else "Data de referência indisponível"
    html = f'''<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>BOVA11 Quant Institucional</title>
    <script src="shared.js"></script>
    <style>
{_BASE_CSS}
        .box {{ background: var(--bg2); border: 1px solid var(--border); border-radius: 12px; padding: 20px; margin-top: 20px; min-width: 0; }}
        .box p {{ color: var(--text2); line-height: 1.6; overflow-wrap: anywhere; }}
    </style>
</head>
<body>
<button id="theme-toggle" onclick="toggleTheme()" title="Alternar tema" aria-label="Alternar tema claro/escuro">◐</button>
<div class="page">
    <h1>📊 Quant Institucional — BOVA11</h1>
    <div class="subtitle">{ref_badge} · Fonte: {html_lib.escape(SOURCE_LABEL)} · dados limitados a D</div>
    <div class="box">
        <p>{html_lib.escape(str(mensagem))}</p>
        <p style="margin-top:12px;">Os cards e gráficos que dependem de histórico externo ficam em <strong>N/A</strong> até o próximo pull válido do mercado. Nenhum dado futuro foi utilizado.</p>
    </div>
</div>
</body>
</html>'''
    return _write_text_atomic(os.path.join(OUTPUT_DIR, 'bova11_quant_institucional.html'), html)


def _to_js_list(series):
    values = []
    for value in series:
        try:
            if pd.isna(value) or not np.isfinite(float(value)):
                values.append(None)
            else:
                values.append(round(float(value), 4))
        except (TypeError, ValueError):
            values.append(None)
    return json.dumps(values)


def _manual_spot_for_date(spot_history_file, ref_date):
    if not spot_history_file:
        return None
    history, _warning = load_spot_history_file(spot_history_file)
    record = history.get(ref_date.isoformat()) if isinstance(history, dict) else None
    if isinstance(record, dict):
        spot = _safe_float(record.get("spot"))
        if spot is not None and spot > 0:
            return spot
    return None


def _resolve_analysis_spot(df, ref_date, spot_history_file=None):
    manual = _manual_spot_for_date(spot_history_file, ref_date)
    if manual is not None:
        return manual
    capped = _limit_df_to_ref(df, ref_date)
    if capped is not None and not capped.empty and "Close" in capped.columns:
        closes = pd.to_numeric(capped["Close"], errors="coerce").dropna()
        if not closes.empty:
            value = _safe_float(closes.iloc[-1])
            if value is not None and value > 0:
                return value
    return None


def _spot_series_from_df(df, ref_date):
    capped = _limit_df_to_ref(df, ref_date)
    if capped is None or capped.empty or "Close" not in capped.columns:
        return {}
    series = {}
    for ts, value in pd.to_numeric(capped["Close"], errors="coerce").dropna().items():
        number = _safe_float(value)
        if number is None or number <= 0:
            continue
        day = ts.date() if hasattr(ts, "date") else ts
        series[day.isoformat()] = number
    return series


def _default_prices_file_for_ref(ref_date):
    ref = normalize_ref_date(ref_date)
    return os.path.join(_BASEDIR, "..", "history", "prices", f"bova11_{ref.isoformat()}.csv")


def _load_prices_csv_series(path, ref_date=None):
    """Lê CSV `date,close` até D sem usar datas futuras; retorna {ISO: close}."""
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            rows = list(reader)
    except OSError:
        return {}
    ref = normalize_ref_date(ref_date) if ref_date is not None else None
    series = {}
    for row in rows:
        raw_date = str((row or {}).get("date") or "").strip()
        try:
            day = date.fromisoformat(raw_date[:10])
        except ValueError:
            continue
        if ref is not None and day > ref:
            continue
        close = _safe_float((row or {}).get("close"))
        if close is None or close <= 0:
            continue
        series[day.isoformat()] = close
    return series


def _history_expiry_points(ref_date, current_term=None):
    """Lê o histórico versionado (somente leitura) como pontos de IV por prazo."""
    path = DEFAULT_SKEW_HISTORY_V2
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except Exception:
        return {}
    series_map = payload.get("series") if isinstance(payload, dict) else None
    if not isinstance(series_map, dict):
        return {}
    ref_iso = ref_date.isoformat()
    candidates = []
    for method_name, by_range in series_map.items():
        if method_name == "legacy_unpaired_v0" or not isinstance(by_range, dict):
            continue
        for range_key, series in by_range.items():
            if not isinstance(series, dict):
                continue
            sessions = series.get("sessions") or {}
            dates = sorted(d for d in sessions if d <= ref_iso)
            if dates:
                candidates.append((dates[-1], len(dates), str(range_key), sessions))
    if not candidates:
        return {}
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    sessions = candidates[-1][3]

    points_by_date = {}
    for iso_date in sorted(sessions):
        if iso_date > ref_iso:
            continue
        try:
            session_day = date.fromisoformat(iso_date)
        except ValueError:
            continue
        points = []
        for label, stats in (sessions[iso_date].get("expiries") or {}).items():
            if not isinstance(stats, dict):
                continue
            # A média da faixa de strikes não representa a IV ATM.
            atm = _safe_float(stats.get("atm_iv_decimal"))
            if atm is None or atm <= 0:
                continue
            exp_iso = expiry_label_to_iso_nearest(label, session_day)
            if not exp_iso:
                continue
            days = (date.fromisoformat(exp_iso) - session_day).days
            if days <= 0:
                continue
            points.append({
                "t_years": days / volatility_term.DAYS_PER_YEAR,
                "atm_iv": atm,
            })
        if points:
            points_by_date[iso_date] = points

    if current_term and current_term.get("session_date") == ref_iso:
        current_points = [
            {"t_years": row.get("t_years"), "atm_iv": row.get("atm_iv")}
            for row in (current_term.get("expiries") or [])
            if row.get("atm_iv") is not None and row.get("t_years")
        ]
        if current_points:
            points_by_date[ref_iso] = current_points
    return points_by_date


def build_option_analysis(
    ref_date,
    spot=None,
    *,
    df=None,
    data_dir=None,
    spot_history_file=None,
    flip_strike=None,
    lookback_days=365,
    target_days=30,
    prices_file=None,
    spot_series=None,
):
    """Calcula termo, RR25/BF25, prêmios, correlação e distribuição para D.

    O histórico de IV ATM a prazo constante é reconstruído a partir dos CSVs
    de fechamento (``load_option_session`` + ``analyze_session_chain``) com os
    spots históricos observados até D, sem lookahead nem IV imputada. Se a
    série de spots não vier de ``df``/``spot_series``, lê o CSV de preços
    histórico versionado de D quando existir.
    """
    ref = normalize_ref_date(ref_date)
    data_dir = data_dir or DEFAULT_DATA_DIR
    if spot_series is None:
        if df is not None:
            spot_series = _spot_series_from_df(df, ref)
        else:
            source_file = prices_file or _default_prices_file_for_ref(ref)
            spot_series = _load_prices_csv_series(source_file, ref)
    else:
        normalized_spots = {}
        for key, value in (spot_series or {}).items():
            try:
                day = normalize_ref_date(key)
            except ValueError:
                continue
            if day > ref:
                continue
            number = _safe_float(value)
            if number is not None and number > 0:
                normalized_spots[day.isoformat()] = number
        spot_series = normalized_spots
    if spot is None:
        spot = _resolve_analysis_spot(df, ref, spot_history_file)
    if spot is None and spot_series:
        spot = spot_series.get(ref.isoformat())

    expiries = volatility_term.load_option_session(data_dir, ref)
    if expiries:
        term_panel = volatility_term.analyze_session_chain(
            expiries, session_date=ref.isoformat(), spot=spot
        )
    else:
        term_panel = {
            "available": False,
            "session_date": ref.isoformat(),
            "spot": spot,
            "expiries": [],
            "forward_vols": [],
            "expected_move": None,
            "warnings": ["Sem arquivos de fechamento para a data de referência."],
        }

    reconstruction = volatility_term.reconstruct_historical_expiry_points(
        data_dir,
        spot_series or {},
        ref_date=ref,
        lookback_days=int(lookback_days),
    )
    points_by_date = reconstruction.get("points_by_date") or {}
    if not points_by_date and not spot_series:
        term_panel.setdefault("warnings", []).append(
            "Sem spots históricos até D para reconstruir IV ATM dos CSVs."
        )
    historical_panel = volatility_term.build_historical_volatility_panel(
        points_by_date,
        spot_series or {},
        ref_date=ref,
        target_days=target_days,
        windows=(20, 60),
    )
    historical_panel["reconstruction"] = {
        key: value for key, value in reconstruction.items()
        if key != "points_by_date"
    }
    term_panel["historical"] = historical_panel

    metrics_by_label = {
        row.get("label"): row for row in (term_panel.get("expiries") or [])
    }
    best_distribution = None
    attempts = []
    model_alternatives = []
    for entry in expiries:
        label = entry.get("label")
        t_years = entry.get("t_years")
        row = metrics_by_label.get(label) or {}
        forward = row.get("forward")
        if forward is None:
            forward = volatility_term.infer_forward(
                entry.get("records"), t_years, spot=spot
            )
        atm_iv = row.get("atm_iv")
        distribution = implied_distribution.build_implied_distribution(
            entry.get("records") or [],
            spot=spot,
            forward=forward,
            t_years=t_years,
            rate=0.0,
            flip=flip_strike,
        )
        distribution["expiry_label"] = label
        distribution["expiry_date"] = entry.get("expiry_date")
        alternatives = implied_distribution.build_distribution_alternatives(
            entry.get("records") or [],
            spot=spot,
            forward=forward,
            t_years=t_years,
            rate=0.0,
            expiry=entry.get("expiry_date"),
            atm_iv=atm_iv,
            flip=flip_strike,
        )
        for key in ("lognormal", "iv_surface"):
            alternatives[key]["expiry_label"] = label
            alternatives[key]["expiry_date"] = entry.get("expiry_date")
        model_alternatives.append({
            "label": label,
            "expiry_date": entry.get("expiry_date"),
            "t_years": t_years,
            "forward": forward,
            "atm_iv": atm_iv,
            "lognormal": alternatives["lognormal"],
            "iv_surface": alternatives["iv_surface"],
        })
        attempts.append({
            "label": label,
            "expiry_date": entry.get("expiry_date"),
            "t_years": t_years,
            "forward": forward,
            "atm_iv": atm_iv,
            "available": distribution["available"],
            "reason": distribution.get("reason"),
            "origin": distribution.get("origin"),
            "method": distribution.get("method"),
            "selection": distribution.get("selection"),
            "fit": distribution.get("fit"),
            "model_alternatives": {
                "lognormal": {
                    "available": alternatives["lognormal"].get("available"),
                    "reason": alternatives["lognormal"].get("reason"),
                    "origin": "model",
                    "method": alternatives["lognormal"].get("method"),
                },
                "iv_surface": {
                    "available": alternatives["iv_surface"].get("available"),
                    "reason": alternatives["iv_surface"].get("reason"),
                    "origin": "model",
                    "method": alternatives["iv_surface"].get("method"),
                },
            },
        })
        if distribution["available"] and best_distribution is None:
            best_distribution = distribution

    return {
        "ref_date": ref.isoformat(),
        "spot": spot,
        "term": term_panel,
        "distribution": best_distribution,
        "distribution_attempts": attempts,
        "model_alternatives": model_alternatives,
        "warnings": list(term_panel.get("warnings") or []),
    }


def _render_option_analysis_section(option_analysis):
    if not isinstance(option_analysis, dict):
        option_analysis = {}
    term = option_analysis.get("term") or {}
    session = term.get("session_date") or option_analysis.get("ref_date") or "N/D"
    parts = [f"""
    <section class="section" id="volatility-term" aria-label="Estrutura a termo e distribuição implícita">
        <div class="section-head">
            <h2>Estrutura a termo, assimetria e prêmio de volatilidade</h2>
            <span class="section-meta">Sessão {html_lib.escape(str(session))} · IV em decimal convertida para % na exibição · N/D sem cobertura</span>
        </div>"""]

    expiries = term.get("expiries") or []
    if expiries:
        parts.append("""
        <div class="table-wrap" style="margin-top:10px;">
            <table>
                <thead><tr>
                    <th>Vencimento</th><th>Prazo (dias)</th><th>Forward</th>
                    <th>IV ATM</th><th>RR25 (p.p.)</th><th>BF25 (p.p.)</th>
                    <th>Movimento 1σ aprox.</th>
                </tr></thead><tbody>""")
        for row in expiries:
            days = (row.get("t_years") or 0.0) * volatility_term.DAYS_PER_YEAR
            move = row.get("expected_move") or {}
            if move.get("available"):
                move_txt = (
                    f"R$ {move.get('abs'):,.2f} / "
                    f"{(move.get('pct') or 0.0) * 100.0:,.2f}%"
                )
            else:
                move_txt = "N/D"
            rr = row.get("rr25_pp")
            bf = row.get("bf25_pp")
            parts.append(
                "<tr>"
                f"<td>{html_lib.escape(str(row.get('label') or 'N/D'))}</td>"
                f"<td>{days:,.1f}</td>"
                f"<td>{_fmt_indicator(row.get('forward'), '{:,.2f}')}</td>"
                f"<td>{_fmt_indicator((row.get('atm_iv') or 0) * 100 if row.get('atm_iv') is not None else None, '{:,.2f}') + ('%' if row.get('atm_iv') is not None else '')}</td>"
                f"<td>{_fmt_indicator(rr, '{:,.2f}') + ('%' if rr is not None else '')}</td>"
                f"<td>{_fmt_indicator(bf, '{:,.2f}') + ('%' if bf is not None else '')}</td>"
                f"<td>{html_lib.escape(move_txt)}</td>"
                "</tr>"
            )
        parts.append("</tbody></table></div>")
        parts.append(
            '<p class="section-meta">Movimento de uma volatilidade padrão aproximado: S × IV ATM × √T. '
            'Não é intervalo garantido nem probabilidade.</p>'
        )
        warnings = term.get("warnings") or []
        if warnings:
            parts.append(
                f'<div class="note warn">{html_lib.escape("; ".join(str(w) for w in warnings))}</div>'
            )
    else:
        reason = "; ".join(term.get("warnings") or []) or "sem cadeia de referência"
        parts.append(f'<div class="note">Estrutura a termo indisponível: {html_lib.escape(str(reason))}</div>')

    forward_vols = term.get("forward_vols") or []
    if forward_vols:
        parts.append("""
        <div class="table-wrap" style="margin-top:10px;">
            <table>
                <thead><tr><th>Par de vencimentos</th><th>T1 → T2 (anos)</th><th>Vol forward</th><th>ATM</th><th>Observação</th></tr></thead><tbody>""")
        for row in forward_vols:
            note = "; ".join(row.get("warnings") or []) or str(row.get("reason") or "ok")
            fvol = row.get("forward_vol")
            fatm = row.get("forward_vol_atm")
            parts.append(
                "<tr>"
                f"<td>{html_lib.escape(str(row.get('from_label')))} → {html_lib.escape(str(row.get('to_label')))}</td>"
                f"<td>{_fmt_indicator(row.get('t_near'), '{:.4f}')} → {_fmt_indicator(row.get('t_far'), '{:.4f}')}</td>"
                f"<td>{_fmt_indicator(fvol * 100 if fvol is not None else None, '{:,.2f}') + ('%' if fvol is not None else '')}</td>"
                f"<td>{_fmt_indicator(fatm * 100 if fatm is not None else None, '{:,.2f}') + ('%' if fatm is not None else '')}</td>"
                f"<td>{html_lib.escape(note)}</td>"
                "</tr>"
            )
        parts.append("</tbody></table></div>")

    hist = term.get("historical") or {}
    rank = hist.get("iv_rank") or {}
    corr = hist.get("correlation") or {}
    vp = hist.get("variance_premium_historical") or {}
    current = hist.get("current_iv_minus_realized") or {}
    rank_txt = f"{rank.get('value'):,.1f}%" if rank.get("available") else "N/D"
    maturity = hist.get("maturity") or {}
    maturity_label = hist.get("constant_maturity_label") or maturity.get("label")
    rank_sub = f"{rank.get('prior_count', 0)} sessões anteriores · 365 dias"
    if maturity_label:
        rank_sub += f" · {maturity_label}"
    elif hist.get("target_days"):
        rank_sub += f" · {hist.get('target_days')}d"
    if not rank.get("available") and rank.get("reason"):
        rank_sub += f" · {rank.get('reason')}"
    corr_cells = []
    for window in (20, 60):
        info = (corr.get("windows") or {}).get(window) or {}
        corr_txt = f"{info.get('corr'):,.3f}" if info.get("available") else "N/D"
        corr_sub = f"{info.get('count', 0)} pares"
        if not info.get("available") and info.get("reason"):
            corr_sub += f" · {info.get('reason')}"
        corr_cells.append((f"Correlação spot × ΔIV ATM ({window})", corr_txt, corr_sub))
    vp_txt = (
        f"{(vp.get('mean_variance_premium') or 0.0) * 10000:,.3f} p.p.²"
        if vp.get("available") else "N/D"
    )
    vp_sub = (
        f"{vp.get('count', 0)} maduras · {vp.get('pending', 0)} pendentes"
        if vp.get("available")
        else f"{vp.get('reason') or 'N/D'} · {vp.get('pending', 0)} pendentes"
    )
    cur_txt = (
        f"{(current.get('vol_diff_pp') or 0.0):,.2f} p.p."
        if current.get("available") else "N/D"
    )
    cur_sub = (
        f"IV {current.get('iv') * 100:,.2f}% − realizada passada {current.get('realized_vol') * 100:,.2f}%"
        if current.get("available") else str(current.get("reason") or "N/D")
    )
    parts.append(f"""
        <div class="cards">
            <div class="card"><div class="card-label">IV Rank 365d</div><div class="card-value">{rank_txt}</div><div class="card-sub">{html_lib.escape(rank_sub)}</div></div>
            <div class="card"><div class="card-label">{corr_cells[0][0]}</div><div class="card-value">{corr_cells[0][1]}</div><div class="card-sub">{html_lib.escape(corr_cells[0][2])}</div></div>
            <div class="card"><div class="card-label">{corr_cells[1][0]}</div><div class="card-value">{corr_cells[1][1]}</div><div class="card-sub">{html_lib.escape(corr_cells[1][2])}</div></div>
            <div class="card"><div class="card-label">Prêmio histórico de variância</div><div class="card-value">{vp_txt}</div><div class="card-sub">{html_lib.escape(vp_sub)}</div></div>
            <div class="card"><div class="card-label">Diferencial corrente IV − realizada</div><div class="card-value">{cur_txt}</div><div class="card-sub">{html_lib.escape(cur_sub)}</div></div>
        </div>
        <p class="section-meta">Prêmio histórico = variância implícita menos variância realizada subsequente, liberado só após a maturação. Diferencial corrente = IV atual menos volatilidade realizada passada; são medidas separadas.</p>
    """)
    reconstruction = hist.get("reconstruction") or {}
    if hist.get("constant_maturity_label") or reconstruction:
        recon_txt = (
            f"Origem do histórico: {html_lib.escape(str(hist.get('iv_origin') or 'observed_session_chain_atm_iv'))} · "
            f"{hist.get('sessions', 0)} sessões com IV constante em {hist.get('effective_target_days', hist.get('target_days', 'N/D'))}d · "
            f"sem lookahead, sem IV imputada e sem reutilizar valor antigo como atual."
        )
        if reconstruction:
            recon_txt += (
                f" Cadeias CSV analisadas: {reconstruction.get('sessions_with_atm_iv', 0)}/"
                f"{reconstruction.get('sessions_considered', 0)} sessões consideradas."
            )
        parts.append(f'<p class="section-meta">{recon_txt}</p>')

    dist = option_analysis.get("distribution")
    parts.append("""
        <div class="section-head" style="margin-top:16px;">
            <h2>Distribuição neutra ao risco (Breeden–Litzenberger)</h2>
            <span class="section-meta">Observado: somente calls europeias confirmadas, strikes observados com preços confiáveis · sem preenchimento por modelo</span>
        </div>""")
    attempts = option_analysis.get("distribution_attempts") or []
    if not dist or not dist.get("available"):
        reasons = [
            f"{item.get('label')}: {item.get('reason')}"
            for item in attempts if item.get("reason")
        ]
        reason = "; ".join(reasons) or "cadeia europeia confiável indisponível"
        parts.append(f'<div class="note">Distribuição suprimida: {html_lib.escape(reason)}</div>')
    else:
        label = dist.get("expiry_label") or dist.get("expiry_date") or "N/D"
        selection = dist.get("selection") or {}
        selected_txt = selection.get("selected")
        rejected_txt = selection.get("rejected_count")
        sel_meta = ""
        if selected_txt is not None or rejected_txt is not None:
            sel_meta = (
                f" · Origem: Observado · Filtros BL: {selected_txt if selected_txt is not None else 'N/D'} calls selecionadas, "
                f"{rejected_txt if rejected_txt is not None else 'N/D'} rejeitadas"
            )
            if selection.get("rejected"):
                sel_meta += f" ({selection.get('rejected')})"
        parts.append(f"""
        <p class="section-meta">Vencimento: <strong>{html_lib.escape(str(label))}</strong> ·
        Forward: {_fmt_indicator(dist.get('forward'), 'R$ {:,.2f}')} ·
        Massa coberta: {_fmt_indicator((dist.get('covered_mass') or 0) * 100, '{:,.2f}')}% ·
        Cauda inferior: {_fmt_indicator((dist.get('lower_tail') or 0) * 100, '{:,.2f}')}% ·
        Cauda superior: {_fmt_indicator((dist.get('upper_tail') or 0) * 100, '{:,.2f}')}%{html_lib.escape(sel_meta)}</p>""")
        parts.append("""
        <div class="table-wrap" style="margin-top:10px;">
            <table>
                <thead><tr><th>Percentil</th><th>Strike (R$)</th><th>Identificável</th></tr></thead><tbody>""")
        for level in implied_distribution.PERCENTILE_LEVELS:
            value = (dist.get("percentiles") or {}).get(level)
            ident = (dist.get("percentiles_identifiable") or {}).get(level)
            parts.append(
                "<tr>"
                f"<td>P{level}</td>"
                f"<td>{_fmt_indicator(value, '{:,.2f}')}</td>"
                f"<td>{'sim' if ident else 'N/D'}</td>"
                "</tr>"
            )
        parts.append("</tbody></table></div>")
        skew_txt = (
            f"{dist.get('skewness'):,.3f}" if dist.get("moments_available") else "N/D"
        )
        flip = dist.get("flip")
        flip_txt = (
            f"{dist.get('exceedance_flip') * 100:,.2f}%"
            if flip is not None and dist.get("exceedance_flip") is not None else "N/D"
        )
        parts.append(f"""
        <p class="section-meta" style="margin-top:8px;">Assimetria: <strong>{skew_txt}</strong> ·
        Excedência acima do flip ({html_lib.escape(str(flip if flip is not None else 'não informado'))}): <strong>{flip_txt}</strong> ·
        Soma reportada (cauda + massa + cauda): {_fmt_indicator(dist.get('accounted_total'), '{:.6f}')}</p>
        <div class="note warn">Medida neutra ao risco derivada dos preços observados; não é frequência realizada, não é intervalo garantido e percentis fora da faixa truncada ficam em N/D.</div>""")

    if attempts:
        parts.append("""
        <div class="section-head" style="margin-top:12px;">
            <h3>Tentativas por vencimento e filtros</h3>
        </div>
        <div class="table-wrap" style="margin-top:10px;">
            <table>
                <thead><tr><th>Vencimento</th><th>BL observado</th><th>Filtros / motivo</th><th>Modelo lognormal</th><th>Modelo superfície IV</th></tr></thead><tbody>""")
        for item in attempts:
            selection = item.get("selection") or {}
            rejected = selection.get("rejected") or {}
            filter_bits = []
            if selection:
                filter_bits.append(
                    f"selecionadas={selection.get('selected', 'N/D')} rejeitadas={selection.get('rejected_count', 'N/D')}"
                )
                if rejected:
                    filter_bits.append(
                        "rejeições=" + ", ".join(
                            f"{key}:{value}" for key, value in sorted(rejected.items())
                        )
                    )
            fit = item.get("fit") or {}
            if fit.get("reason"):
                filter_bits.append(f"ajuste={fit.get('reason')}")
            if item.get("reason"):
                filter_bits.append(f"motivo={item.get('reason')}")
            if not filter_bits and selection.get("filter_rules"):
                filter_bits.append("calls europeias confirmadas; preços dentro das ofertas")
            bl_txt = "disponível" if item.get("available") else f"suprimido ({item.get('reason')})"
            model_txt = item.get("model_alternatives") or {}
            log_txt = (
                "disponível" if (model_txt.get("lognormal") or {}).get("available")
                else f"N/D ({(model_txt.get('lognormal') or {}).get('reason') or 'sem dados'})"
            )
            surf_txt = (
                "disponível" if (model_txt.get("iv_surface") or {}).get("available")
                else f"N/D ({(model_txt.get('iv_surface') or {}).get('reason') or 'sem dados'})"
            )
            parts.append(
                "<tr>"
                f"<td>{html_lib.escape(str(item.get('label') or 'N/D'))}</td>"
                f"<td>{html_lib.escape(bl_txt)}</td>"
                f"<td>{html_lib.escape('; '.join(filter_bits) or 'N/D')}</td>"
                f"<td>{html_lib.escape(log_txt)}</td>"
                f"<td>{html_lib.escape(surf_txt)}</td>"
                "</tr>"
            )
        parts.append("</tbody></table></div>")
        parts.append(
            '<p class="section-meta">Cada linha é uma tentativa independente por vencimento. '
            'Rejeições do BL seguem os filtros de call europeia confirmada; modelos alternativos '
            'não substituem nem corrigem preços observados.</p>'
        )

    model_items = option_analysis.get("model_alternatives") or []
    if model_items:
        parts.append("""
        <div class="section-head" style="margin-top:16px;">
            <h3>Alternativas modeladas (estimado, não observado)</h3>
            <span class="section-meta">Modelos separados da distribuição observada · não afirmam estilo de exercício nem probabilidades reais</span>
        </div>""")
        for item in model_items:
            label = item.get("label") or item.get("expiry_date") or "N/D"
            parts.append(
                f'<p class="section-meta" style="margin-top:8px;"><strong>{html_lib.escape(str(label))}</strong> · '
                f'Forward {_fmt_indicator(item.get("forward"), "R$ {:,.2f}")} · '
                f'IV ATM {_fmt_indicator((item.get("atm_iv") or 0) * 100 if item.get("atm_iv") is not None else None, "{:,.2f}")}'
                f'{"%" if item.get("atm_iv") is not None else ""}</p>'
            )
            for key, title in (
                ("lognormal", "Modelo — lognormal neutro ao risco (forward + IV ATM)"),
                ("iv_surface", "Modelo — superfície IV ajustada a preços convexos/decrescentes sem arbitragem"),
            ):
                alt = item.get(key) or {}
                if alt.get("available"):
                    pcts = alt.get("percentiles") or {}
                    def _fmt_pct(level):
                        return _fmt_indicator(pcts.get(level), "R$ {:,.2f}")
                    parts.append(
                        f'<div class="note"><strong>{html_lib.escape(title)}</strong> '
                        f'· Origem: Modelo (estimado) · P5 {_fmt_pct(5)} · P50 {_fmt_pct(50)} · '
                        f'P95 {_fmt_pct(95)} · média {_fmt_indicator(alt.get("mean"), "R$ {:,.2f}")} · '
                        f'assimetria {_fmt_indicator(alt.get("skewness"), "{:,.3f}")} · '
                        f'{html_lib.escape(str(alt.get("note") or ""))}</div>'
                    )
                else:
                    reason = alt.get("reason") or "indisponível"
                    parts.append(
                        f'<div class="note">{html_lib.escape(title)}: N/D ({html_lib.escape(str(reason))}).</div>'
                    )

    parts.append("\n    </section>")
    return "".join(parts)


def gerar_html(df, spot_report=None, ref_date=None, spot_history_file=None,
               option_analysis=None, data_dir=None):
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return gerar_html_sem_dados("Não foi possível obter histórico do BOVA11 via yfinance.", ref_date=ref_date)

    fallback_ref = ref_date if ref_date is not None else df.attrs.get("ref_date")
    ref = normalize_ref_date(fallback_ref) if fallback_ref is not None else None
    work = _limit_df_to_ref(df, ref)
    if work is None or work.empty:
        return gerar_html_sem_dados("Não há pregões do BOVA11 até a data de referência.", ref_date=ref)

    attrs = dict(df.attrs)
    attrs.update(work.attrs)
    work = calcular_indicadores(work, ref)
    work.attrs.update(attrs)

    if spot_report is None and spot_history_file:
        spot_report = build_spot_report(work, spot_history_file, ref_date=ref)
    if spot_report is None:
        spot_report = build_spot_report(work, None, ref_date=ref)

    last_price_row = work.dropna(subset=["Close"]).iloc[-1]
    indicator_rows = work.dropna(subset=["RevL", "MoM_Z"]) if {"RevL", "MoM_Z"}.issubset(work.columns) else work.iloc[0:0]
    last = indicator_rows.iloc[-1] if not indicator_rows.empty else last_price_row
    last_index = last.name
    last_date = _format_br_date(last_index)

    ibov_valid = work["IBOV_Close"].dropna() if "IBOV_Close" in work.columns else pd.Series(dtype=float)
    common_dates = work.dropna(subset=["Close", "IBOV_Close"]).index if "IBOV_Close" in work.columns else []
    last_common = common_dates.max() if len(common_dates) > 0 else None
    sessions = len(work)
    ibov_sessions = int(ibov_valid.shape[0]) if hasattr(ibov_valid, "shape") else 0
    rpct_sessions = int(work["R_pct"].notna().sum()) if "R_pct" in work.columns else 0
    first_date = work.index.min()
    last_available = work.index.max()

    mode_val = last.get("Mode") if hasattr(last, "get") else None
    if not isinstance(mode_val, str) or not mode_val:
        mode_val = "—"
    mode_pair = MODE_CSS.get(mode_val, ("var(--text)", "#c9d1d9"))
    mode_color = mode_pair[0]

    trend_val = last.get("Trend") if hasattr(last, "get") else None
    if trend_val == "Bull":
        trend_icon = "▲ Alta"
    elif trend_val == "Bear":
        trend_icon = "▼ Baixa"
    else:
        trend_icon = "N/A"

    vol_val = last.get("VolRegime") if hasattr(last, "get") else None
    if vol_val == "HighVol":
        vol_icon = "🔴 Alta Vol"
    elif vol_val == "LowVol":
        vol_icon = "🟢 Baixa Vol"
    else:
        vol_icon = "N/A"

    close_value = _safe_float(last_price_row.get("Close"))
    revl_value = _safe_float(last.get("RevL")) if hasattr(last, "get") else None
    momz_value = _safe_float(last.get("MoM_Z")) if hasattr(last, "get") else None
    rpct_value = _safe_float(last.get("R_pct")) if hasattr(last, "get") else None

    close_txt = _fmt_indicator(close_value, "{:.2f}")
    revl_txt = _fmt_indicator(revl_value, "{:.2f}")
    momz_txt = _fmt_indicator(momz_value, "{:+.2f}")
    rpct_txt = _fmt_indicator(rpct_value, "{:.1f}")
    rpct_display = f"{rpct_txt}%" if rpct_value is not None else "N/A"
    momz_color = "var(--grn)" if (momz_value is not None and momz_value >= 0) else "var(--red)"
    rpct_color = "var(--grn)" if (rpct_value is not None and rpct_value >= 50) else "var(--red)"
    trend_color = "var(--grn)" if trend_val == "Bull" else ("var(--red)" if trend_val == "Bear" else "var(--text2)")

    labels = [d.strftime("%Y-%m-%d") for d in work.index]
    js_labels = json.dumps(labels).replace("</", "<\\/")
    js_close = _to_js_list(work["Close"])
    js_revl = _to_js_list(work["RevL"] if "RevL" in work.columns else [])
    js_ema50 = _to_js_list(work["EMA50"] if "EMA50" in work.columns else [])
    js_ema200 = _to_js_list(work["EMA200"] if "EMA200" in work.columns else [])
    js_momz = _to_js_list(work["MoM_Z"] if "MoM_Z" in work.columns else [])
    js_rpct = _to_js_list(work["R_pct"] if "R_pct" in work.columns else [])
    js_atr14 = _to_js_list(work["ATR14"] if "ATR14" in work.columns else [])

    source_warning = attrs.get("source_warning") or work.attrs.get("source_warning")
    source_note = f'<div class="note warn">{html_lib.escape(str(source_warning))}</div>' if source_warning else ""
    coverage_note = ""
    if not indicator_rows.size:
        coverage_note = '<div class="note">Histórico insuficiente para RevL/MoM completos (mínimo de 60 pregões); indicadores ficam em N/A.</div>'
    if rpct_value is None and rpct_sessions == 0:
        coverage_note += '<div class="note">Força relativa indisponível: cobertura conjunta BOVA11/IBOV insuficiente ou ausente.</div>'

    ref_txt = _format_br_date(ref) if ref else "N/A"
    last_common_txt = _format_br_date(last_common) if last_common is not None else "indisponível"
    fallback_items = "".join([
        f"<li>Preço (Close não ajustado): R$ {html_lib.escape(close_txt)} em {html_lib.escape(last_date)}</li>",
        f"<li>RevL: {html_lib.escape(revl_txt)} · Momentum Z: {html_lib.escape(momz_txt)} · Força relativa vs IBOV: {html_lib.escape(rpct_display)}</li>",
        f"<li>Tendência: {html_lib.escape(trend_icon)} · Volatilidade: {html_lib.escape(vol_icon)} · Mode: {html_lib.escape(mode_val)}</li>",
        f"<li>Cobertura: {sessions} sessões BOVA11, {ibov_sessions} sessões IBOV, {rpct_sessions} sessões com R_pct; último pregão comum: {html_lib.escape(last_common_txt)}</li>",
        f"<li>Divergências de spot manual: {spot_report.get('divergence_count', 0)} em {spot_report.get('compared', 0)} comparados até D.</li>",
    ])

    spot_section = _render_spot_section(spot_report)

    if option_analysis is None:
        try:
            option_analysis = build_option_analysis(
                ref,
                df=work,
                data_dir=data_dir,
                spot_history_file=spot_history_file,
            )
        except Exception as exc:
            option_analysis = {
                "ref_date": ref.isoformat() if ref else None,
                "term": {
                    "session_date": ref.isoformat() if ref else None,
                    "expiries": [],
                    "forward_vols": [],
                    "warnings": [f"Falha ao calcular análise de opções: {exc}"],
                },
                "distribution": None,
                "distribution_attempts": [],
            }
    option_section = _render_option_analysis_section(option_analysis)

    html = f'''<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>BOVA11 Quant Institucional</title>
    <script defer src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
    <script src="shared.js"></script>
    <style>
{_BASE_CSS}
    </style>
</head>
<body>
<button id="theme-toggle" onclick="toggleTheme()" title="Alternar tema" aria-label="Alternar tema claro/escuro">◐</button>
<div class="page">
    <header class="top">
        <div class="top-main">
            <h1>📊 Quant Institucional — BOVA11</h1>
            <div class="subtitle">Fonte: {html_lib.escape(SOURCE_LABEL)} · dados limitados à data de referência (sem futuro)</div>
        </div>
    </header>
    <div class="badges">
        <span class="badge">Data de referência (D): {html_lib.escape(ref_txt)} · {html_lib.escape(ref.isoformat() if ref else 'N/A')}</span>
        <span class="badge">Último pregão BOVA11: {html_lib.escape(last_date)} ({html_lib.escape(last_available.date().isoformat() if hasattr(last_available, 'date') else str(last_available))})</span>
        <span class="badge">Último pregão comum BOVA11/IBOV: {html_lib.escape(last_common_txt)}</span>
        <span class="badge">Cobertura: {sessions} sessões BOVA11 · {ibov_sessions} sessões IBOV · {rpct_sessions} com R_pct</span>
        <span class="badge">Intervalo: {html_lib.escape(_format_br_date(first_date))} → {html_lib.escape(_format_br_date(last_available))}</span>
    </div>
    {source_note}
    {coverage_note}

    <div class="cards">
        <div class="card">
            <div class="card-label">Preço</div>
            <div class="card-value">R$ {html_lib.escape(close_txt)}</div>
            <div class="card-sub">RevL: {html_lib.escape(revl_txt)}</div>
        </div>
        <div class="card">
            <div class="card-label">Momentum (Z)</div>
            <div class="card-value" style="color:{momz_color}">{html_lib.escape(momz_txt)}</div>
            <div class="card-sub">Z-Score 20d/60d</div>
        </div>
        <div class="card">
            <div class="card-label">Força Relativa</div>
            <div class="card-value" style="color:{rpct_color}">{html_lib.escape(rpct_display)}</div>
            <div class="card-sub">Percentil vs IBOV</div>
        </div>
        <div class="card">
            <div class="card-label">Tendência</div>
            <div class="card-value" style="color:{trend_color}; font-size:1.1rem;">{html_lib.escape(trend_icon)}</div>
            <div class="card-sub">EMA50 vs EMA200</div>
        </div>
        <div class="card">
            <div class="card-label">Volatilidade</div>
            <div class="card-value" style="font-size:1rem;">{html_lib.escape(vol_icon)}</div>
            <div class="card-sub">ATR20 vs média 252d</div>
        </div>
        <div class="card">
            <div class="card-label">Mode</div>
            <div class="card-value" style="color:{mode_color}; font-size:1.1rem;">{html_lib.escape(mode_val)}</div>
            <div class="card-sub">RevL + MoM_Z</div>
        </div>
    </div>

    {spot_section}

    {option_section}

    <div class="section">
        <div class="toolbar" role="group" aria-label="Controles de zoom dos gráficos">
            <button type="button" class="zoom-btn" data-window="5" aria-label="Mostrar últimos 5 pregões">5 pregões</button>
            <button type="button" class="zoom-btn" data-window="20" aria-label="Mostrar últimos 20 pregões">20</button>
            <button type="button" class="zoom-btn" data-window="60" aria-label="Mostrar últimos 60 pregões">60</button>
            <button type="button" class="zoom-btn" data-window="all" aria-label="Mostrar todo o período">Tudo</button>
            <button type="button" class="zoom-btn" data-window="all" aria-label="Redefinir zoom">Reset</button>
            <button type="button" class="zoom-btn" data-zoom="in" aria-label="Aprofundar zoom">＋</button>
            <button type="button" class="zoom-btn" data-zoom="out" aria-label="Reduzir zoom">−</button>
            <span class="toolbar-status" id="zoom-status" aria-live="polite">{sessions} de {sessions} pregões</span>
        </div>
        <p class="section-meta">O zoom usa botões e não captura a rolagem da página. Arraste os gráficos apenas quando disponível no dispositivo.</p>
    </div>

    <div class="chart-block" id="chart-block-price">
        <div class="chart-title">Preço vs RevL / EMA50 / EMA200 <span>Close não ajustado · até {html_lib.escape(ref_txt)}</span></div>
        <div class="chart-wrap"><canvas id="chartPrice" aria-label="Gráfico de preço do BOVA11" role="img"></canvas></div>
    </div>
    <div class="chart-block" id="chart-block-mom">
        <div class="chart-title">Momentum — Z-Score (20d normalizado 60d)</div>
        <div class="chart-wrap sm"><canvas id="chartMom" aria-label="Gráfico de momentum Z-Score" role="img"></canvas></div>
    </div>
    <div class="chart-block" id="chart-block-rs">
        <div class="chart-title">Força Relativa vs IBOV — Percentil 252d</div>
        <div class="chart-wrap sm"><canvas id="chartRS" aria-label="Gráfico de força relativa vs IBOV" role="img"></canvas></div>
    </div>
    <div class="chart-block" id="chart-block-atr">
        <div class="chart-title">Volatilidade — ATR14</div>
        <div class="chart-wrap sm"><canvas id="chartATR" aria-label="Gráfico de ATR14" role="img"></canvas></div>
    </div>

    <div id="chart-fallback" class="section chart-fallback" hidden>
        <h2>Resumo textual dos indicadores</h2>
        <p class="section-meta">A biblioteca externa Chart.js não carregou. Os valores principais continuam disponíveis abaixo.</p>
        <ul>{fallback_items}</ul>
    </div>
    <noscript>
        <div class="section chart-fallback">
            <h2>Resumo textual dos indicadores</h2>
            <ul>{fallback_items}</ul>
        </div>
    </noscript>

    <script>
    (function() {{
        const LABELS = {js_labels};
        const CLOSE  = {js_close};
        const REVL   = {js_revl};
        const EMA50  = {js_ema50};
        const EMA200 = {js_ema200};
        const MOMZ   = {js_momz};
        const RPCT   = {js_rpct};
        const ATR14  = {js_atr14};

        let chartsStarted = false;
        let fallbackShown = false;

        function showFallback() {{
            const fallback = document.getElementById('chart-fallback');
            if (fallback) fallback.hidden = false;
            document.querySelectorAll('.chart-block, .toolbar').forEach(function(el) {{ el.hidden = true; }});
            fallbackShown = true;
        }}

        function initCharts() {{
            if (chartsStarted || typeof Chart === 'undefined') return;
            chartsStarted = true;
            if (fallbackShown) {{
                const fallback = document.getElementById('chart-fallback');
                if (fallback) fallback.hidden = true;
                document.querySelectorAll('.chart-block, .toolbar').forEach(function(el) {{ el.hidden = false; }});
            }}

            const ALL_CHARTS = [];
            let viewStart = 0;

        const COMMON_OPTS = {{
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            interaction: {{ mode: 'index', intersect: false }},
            plugins: {{
                legend: {{ labels: {{ color: '#8b949e', boxWidth: 12, font: {{ size: 11 }} }} }},
                tooltip: {{ backgroundColor: '#161b22', titleColor: '#c9d1d9', bodyColor: '#8b949e', borderColor: '#30363d', borderWidth: 1 }}
            }},
            scales: {{
                x: {{
                    ticks: {{ color: '#8b949e', maxTicksLimit: 12, maxRotation: 0, font: {{ size: 10 }} }},
                    grid: {{ color: 'rgba(139,148,158,0.18)' }}
                }},
                y: {{
                    ticks: {{ color: '#8b949e', font: {{ size: 10 }} }},
                    grid: {{ color: 'rgba(139,148,158,0.18)' }}
                }}
            }}
        }};

        function cloneOptions(extra) {{
            const base = JSON.parse(JSON.stringify(COMMON_OPTS));
            return Object.assign({{}}, base, extra || {{}});
        }}

        function makeChart(canvasId, config) {{
            const el = document.getElementById(canvasId);
            if (!el) return;
            const chart = new Chart(el, config);
            ALL_CHARTS.push(chart);
        }}

        makeChart('chartPrice', {{
            type: 'line',
            data: {{
                labels: LABELS,
                datasets: [
                    {{ label: 'Preço',  data: CLOSE,  borderColor: '#58a6ff', borderWidth: 1.5, pointRadius: 0, tension: 0.2 }},
                    {{ label: 'RevL',   data: REVL,   borderColor: '#d29922', borderWidth: 1.5, borderDash: [5,3], pointRadius: 0, tension: 0.2 }},
                    {{ label: 'EMA50',  data: EMA50,  borderColor: '#3fb950', borderWidth: 1, pointRadius: 0 }},
                    {{ label: 'EMA200', data: EMA200, borderColor: '#f85149', borderWidth: 1, pointRadius: 0 }}
                ]
            }},
            options: cloneOptions()
        }});

        const momColors = MOMZ.map(function(v) {{ return v === null ? '#8b949e' : (v >= 0 ? '#3fb950' : '#f85149'); }});
        makeChart('chartMom', {{
            type: 'bar',
            data: {{
                labels: LABELS,
                datasets: [{{ label: 'MoM Z-Score', data: MOMZ, backgroundColor: momColors, borderWidth: 0 }}]
            }},
            options: cloneOptions()
        }});

        makeChart('chartRS', {{
            type: 'line',
            data: {{
                labels: LABELS,
                datasets: [{{ label: 'R% vs IBOV', data: RPCT, borderColor: '#d29922', borderWidth: 1.5, pointRadius: 0, tension: 0.2 }}]
            }},
            options: cloneOptions()
        }});

        makeChart('chartATR', {{
            type: 'line',
            data: {{
                labels: LABELS,
                datasets: [{{ label: 'ATR14', data: ATR14, borderColor: '#bc8cff', borderWidth: 1.5, pointRadius: 0, tension: 0.2 }}]
            }},
            options: cloneOptions()
        }});

        function applyWindow(start, count) {{
            const total = LABELS.length;
            if (!total) return;
            let size = count === null || count === undefined ? total : Math.max(2, Math.min(total, count));
            if (total === 1) size = 1;
            let s = Math.max(0, Math.min(start, total - size));
            const e = s + size - 1;
            viewStart = s;
            ALL_CHARTS.forEach(function(chart) {{
                chart.options.scales.x.min = LABELS[s];
                chart.options.scales.x.max = LABELS[e];
                chart.update('none');
            }});
            const status = document.getElementById('zoom-status');
            if (status) status.textContent = (e - s + 1) + ' de ' + total + ' pregões';
        }}

        function currentSize() {{
            const min = ALL_CHARTS[0] && ALL_CHARTS[0].options.scales.x.min;
            const max = ALL_CHARTS[0] && ALL_CHARTS[0].options.scales.x.max;
            if (min === undefined || min === null || max === undefined || max === null) return LABELS.length;
            const s = Math.max(0, LABELS.indexOf(min));
            const e = Math.max(s, LABELS.indexOf(max));
            return e - s + 1;
        }}

        document.querySelectorAll('[data-window]').forEach(function(btn) {{
            btn.addEventListener('click', function() {{
                const value = btn.getAttribute('data-window');
                if (value === 'all') applyWindow(0, LABELS.length);
                else applyWindow(LABELS.length - parseInt(value, 10), parseInt(value, 10));
            }});
        }});
        document.querySelectorAll('[data-zoom]').forEach(function(btn) {{
            btn.addEventListener('click', function() {{
                const size = currentSize();
                const mode = btn.getAttribute('data-zoom');
                if (mode === 'in') {{
                    const next = Math.max(2, Math.floor(size / 2));
                    const center = viewStart + Math.floor(size / 2);
                    applyWindow(center - Math.floor(next / 2), next);
                }} else {{
                    const next = Math.min(LABELS.length, Math.ceil(size * 2));
                    const center = viewStart + Math.floor(size / 2);
                    applyWindow(center - Math.floor(next / 2), next);
                }}
            }});
        }});

        window.addEventListener('resize', function() {{
            ALL_CHARTS.forEach(function(chart) {{ chart.resize(); }});
        }});
        }}

        function tryStart() {{
            initCharts();
            if (!chartsStarted) showFallback();
        }}
        if (document.readyState === 'loading') {{
            document.addEventListener('DOMContentLoaded', tryStart);
        }} else {{
            tryStart();
        }}
        window.addEventListener('load', tryStart);
        window.setTimeout(function() {{ if (!chartsStarted) showFallback(); }}, 2500);
    }})();
    </script>
</div>
</body>
</html>'''

    return _write_text_atomic(os.path.join(OUTPUT_DIR, 'bova11_quant_institucional.html'), html)


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════════════════

def main(argv=None):
    parser = argparse.ArgumentParser(
        description="BOVA11 Quant Institucional — RevL / MoM / Força Relativa"
    )
    parser.add_argument(
        "--ref-date",
        type=_parse_iso_date_arg,
        default=None,
        help="Data de referência D em ISO YYYY-MM-DD. Limita toda a série (sem dados futuros).",
    )
    parser.add_argument(
        "--spot-history-file",
        default=None,
        help="Caminho do histórico manual de spots (JSON) para expor divergências sem substituir preços.",
    )
    parser.add_argument(
        "--prices-output",
        default=None,
        help="Arquivo CSV UTF-8 (date,close) para exportar os preços não ajustados do ETF até D.",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Diretório dos CSVs de fechamento para termo, prêmios e distribuição implícita.",
    )
    args = parser.parse_args(argv)

    ref = normalize_ref_date(args.ref_date)

    print()
    print("=" * 60)
    print("  BOVA11 Quant Institucional — RevL / MoM / Força Relativa")
    print("=" * 60)
    print(f"  Data de referência: {ref.isoformat()}")

    df = download_data(ref)
    if df is None or df.empty:
        out_path = gerar_html_sem_dados(
            "Não foi possível obter histórico do BOVA11 via yfinance até a data de referência.",
            ref_date=ref,
        )
        print(f"\n  ⚠️ Dashboard gerado em modo degradado: {os.path.relpath(out_path)}")
        print("=" * 60)
        print()
        return

    df = calcular_indicadores(df, ref)
    spot_report = build_spot_report(df, args.spot_history_file, ref_date=ref)
    if spot_report.get("warning"):
        print(f"  ⚠️ {spot_report['warning']}")
    print(
        f"  Divergências spot manual: {spot_report.get('divergence_count', 0)} "
        f"em {spot_report.get('compared', 0)} comparados até D."
    )

    out_path = gerar_html(
        df,
        spot_report=spot_report,
        ref_date=ref,
        spot_history_file=args.spot_history_file,
        data_dir=args.data_dir,
    )
    print(f"  ✅ HTML gerado: {os.path.relpath(out_path)}")

    if args.prices_output:
        rows = build_prices_rows(df, ref)
        if rows:
            target = write_prices_csv_atomic(args.prices_output, rows)
            print(f"  ✅ Preços exportados ({len(rows)} sessões): {target}")
        else:
            print("  ⚠️ Nenhum preço elegível para exportação; arquivo de preços não foi alterado.")

    last_rows = df.dropna(subset=["RevL", "MoM_Z"])
    if not last_rows.empty:
        last = last_rows.iloc[-1]
        print(f"\n  📅 Último pregão  : {last.name.date()}")
        print(f"  💰 Close         : R$ {last['Close']:.2f}")
        print(f"  📐 RevL          : R$ {last['RevL']:.2f}")
        print(f"  📈 MoM Z-Score   : {last['MoM_Z']:+.2f}")
        if pd.notna(last.get("R_pct")):
            print(f"  🔀 Força Rel     : {last['R_pct']:.1f}%")
        else:
            print("  🔀 Força Rel     : N/A")
        print(f"  📊 Trend         : {last.get('Trend') or 'N/A'}")
        print(f"  🌡️  VolRegime     : {last.get('VolRegime') or 'N/A'}")
        print(f"  🎨 Mode          : {last.get('Mode') or '—'}")
    else:
        print(f"\n  📅 Último preço  : {df.index.max().date()} (indicadores completos indisponíveis)")
    print("=" * 60)
    print()


if __name__ == '__main__':
    main()
