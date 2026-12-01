"""Read the optional, dated BOVA11 options quote export."""

from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
import re
from typing import Optional
from zipfile import BadZipFile

from bova11_expiry_family import finite_number, matches_expiry_family


COLUMNS = (
    "Ticker", "Vencimento", "Tipo", "Strike", "Último", "Data/Hora",
    "Núm. de Neg.", "Vol. Financeiro", "Vol. Impl. (%)",
)
TICKER = re.compile(r"BOVA[A-X]\d+(?:W[1-5])?")


@dataclass(frozen=True)
class OptionQuote:
    ticker: str
    expiry: str
    side: str
    strike: float
    trade_date: Optional[str]
    last: Optional[float]
    trades: Optional[int]
    volume: Optional[float]
    iv: Optional[float]


def _iso_date(value):
    if isinstance(value, datetime):
        value = value.date()
    return value.isoformat() if isinstance(value, date) else None


@lru_cache(maxsize=8)
def _read_snapshot(path, session, _mtime_ns, _size):
    try:
        from openpyxl import load_workbook
    except ImportError as error:
        raise RuntimeError("Instale openpyxl para ler a planilha de opções.") from error

    try:
        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    except BadZipFile as error:
        raise ValueError(f"Arquivo XLSX inválido: {path}") from error
    try:
        rows = iter(workbook.active.values)
        headers = next(rows, ())
        if "Ticker" not in headers:
            headers = next(rows, ())
        if not set(COLUMNS).issubset(headers):
            raise ValueError(f"Cabeçalho de cotações inválido: {path}")

        quotes = {}
        for values in rows:
            row = dict(zip(headers, values))
            ticker = str(row.get("Ticker") or "").strip().upper()
            if not TICKER.fullmatch(ticker):
                continue
            expiry = _iso_date(row.get("Vencimento"))
            strike = finite_number(row.get("Strike"))
            side = str(row.get("Tipo")).strip().lower()
            family = "Semanal" if re.search(r"W[1-5]$", ticker) else "Mensal"
            if (not expiry or expiry < session or not strike or strike <= 0
                    or side not in ("call", "put")
                    or not matches_expiry_family(ticker, expiry, family, side)):
                raise ValueError(f"Identificação inválida para {ticker}: {path}")
            trade_date = _iso_date(row.get("Data/Hora"))
            trades = finite_number(row.get("Núm. de Neg."))
            volume = finite_number(row.get("Vol. Financeiro"))
            last = finite_number(row.get("Último"))
            iv = finite_number(row.get("Vol. Impl. (%)"))
            quote = OptionQuote(
                ticker, expiry, side, strike, trade_date,
                last if last is not None and last > 0 else None,
                int(trades) if trades is not None and trades >= 0 and trades.is_integer() else None,
                volume if volume is not None and volume >= 0 else None,
                iv * 100 if iv is not None and iv > 0 else None,
            )
            key = (expiry, ticker)
            if key in quotes and quotes[key] != quote:
                raise ValueError(f"Cotações conflitantes para {ticker}: {path}")
            quotes[key] = quote
    finally:
        workbook.close()
    if max((q.trade_date or "" for q in quotes.values()), default="") != session:
        raise ValueError(f"Data do último negócio incompatível com {session}: {path}")
    return quotes


def load_options_snapshot(data_dir, session):
    """Index the export for this session by (expiry, ticker), if present."""
    path = Path(data_dir) / f"bova11_options_{session}.xlsx"
    if not path.is_file():
        return {}
    stat = path.stat()
    return _read_snapshot(path.resolve(), session, stat.st_mtime_ns, stat.st_size)
