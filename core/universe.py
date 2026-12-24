"""Instrument universe: classify every BingX symbol into a trading category.

BingX lists 1300+ perpetual swap symbols across four fundamentally
different asset classes.  Trading them all with one strategy is like
using a hammer on a violin - the scalping approach works for crypto's
1-minute impulses but destroys value on gold's multi-day trends.

Categories are determined by the symbol prefix:
- NCCO*  -> METAL_COMMODITY  (gold, silver, oil, natural gas)
- NCSK*  -> SYNTH_INDEX_STOCK (Nasdaq, S&P, SOX, individual stocks)
- NCSI*  -> SYNTH_INDEX_STOCK (index variants)
- NCFX*  -> FOREX             (USD/JPY, EUR/USD, GBP/USD, exotic pairs)
- other  -> CRYPTO_PERP       (BTC, ETH, alts, memes)

Each category maps to one or more trading profiles (see
core/profile.py) with their own timeframes, sessions and strategies.
"""

import re
from dataclasses import dataclass, field
from typing import Iterable

# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------

CRYPTO_PERP = "crypto_perp"
FOREX = "forex"
SYNTH_INDEX_STOCK = "synth_index_stock"
METAL_COMMODITY = "metal_commodity"

CATEGORIES = (CRYPTO_PERP, FOREX, SYNTH_INDEX_STOCK, METAL_COMMODITY)

# Symbol prefixes -> category.  Order matters: first match wins.
_PREFIX_MAP = (
    ("NCCO", METAL_COMMODITY),
    ("NCSK", SYNTH_INDEX_STOCK),
    ("NCSI", SYNTH_INDEX_STOCK),
    ("NCFX", FOREX),
)

# Well-known crypto-wrapped commodities (trade like crypto but track
# metals; classify separately for now, revisit when metal profiles run).
_KNOWN_WRAPPED = {
    "XAUT-USDT": METAL_COMMODITY,  # Tether Gold
}

_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}-USDT$")


def classify(symbol: str) -> str:
    """Return the trading category for one BingX symbol."""
    if not isinstance(symbol, str) or not _SYMBOL_RE.fullmatch(symbol):
        return CRYPTO_PERP  # defensive: unknown format -> crypto
    if symbol in _KNOWN_WRAPPED:
        return _KNOWN_WRAPPED[symbol]
    for prefix, category in _PREFIX_MAP:
        if symbol.startswith(prefix):
            return category
    return CRYPTO_PERP


# ---------------------------------------------------------------------------
# Universe description
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CategoryInfo:
    """Static facts about one asset category."""
    name: str
    label: str
    volume_rank: int          # 1 = biggest total volume on BingX
    hours_utc: str            # when the underlying market is active
    volatility: str           # low / medium / high
    best_sessions: str        # which sessions have the most edge
    scalping: bool            # does 1m-pump scalping make sense?
    intraday: bool            # does 1h-based intraday make sense?
    swing: bool               # does 4h/1d swing make sense?


CATEGORY_INFO = {
    CRYPTO_PERP: CategoryInfo(
        name=CRYPTO_PERP,
        label="🔗 Крипта",
        volume_rank=1,
        hours_utc="24/7",
        volatility="high",
        best_sessions="США, Азия",
        scalping=True,
        intraday=True,
        swing=True,
    ),
    METAL_COMMODITY: CategoryInfo(
        name=METAL_COMMODITY,
        label="🥇 Металлы/сырьё",
        volume_rank=2,
        hours_utc="24/5",
        volatility="low",
        best_sessions="Лондон, США",
        scalping=False,
        intraday=False,
        swing=True,
    ),
    FOREX: CategoryInfo(
        name=FOREX,
        label="💱 Форекс",
        volume_rank=3,
        hours_utc="24/5",
        volatility="low",
        best_sessions="Лондон, США",
        scalping=False,
        intraday=True,
        swing=True,
    ),
    SYNTH_INDEX_STOCK: CategoryInfo(
        name=SYNTH_INDEX_STOCK,
        label="📈 Индексы/акции",
        volume_rank=4,
        hours_utc="14:30-21:00 (США)",
        volatility="medium",
        best_sessions="только США",
        scalping=False,   # except at open (ORB)
        intraday=True,
        swing=False,      # market closed outside session
    ),
}


def split_universe(symbols: Iterable[str]) -> dict[str, list[str]]:
    """Split a list of symbols into {category: [symbols]}."""
    result: dict[str, list[str]] = {cat: [] for cat in CATEGORIES}
    for symbol in symbols:
        result[classify(symbol)].append(symbol)
    for category in result:
        result[category].sort()
    return result


def filter_by_category(
    symbols: Iterable[str], *categories: str
) -> list[str]:
    """Keep only symbols belonging to the given categories."""
    wanted = set(categories)
    return sorted(s for s in symbols if classify(s) in wanted)
