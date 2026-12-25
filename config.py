import os
import re
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

CONFIG_ERRORS: list[str] = []


def _env_str(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        CONFIG_ERRORS.append(f"{name}={raw!r} — ожидалось целое число")
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        CONFIG_ERRORS.append(f"{name}={raw!r} — ожидалось число")
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_path(name: str, default: Path) -> str:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return str(default)
    path = Path(raw.strip()).expanduser()
    if not path.is_absolute():
        path = BASE_DIR / path
    return str(path)


# ---------------------------------------------------------------------------
# Telegram / web
# ---------------------------------------------------------------------------
TELEGRAM_TOKEN = _env_str("TELEGRAM_TOKEN")
USER_ID_RAW = _env_str("USER_ID")
USER_ID: int | None = int(USER_ID_RAW) if USER_ID_RAW.isdigit() else None

PORT = _env_int("PORT", 8000)
WEB_HOST = _env_str("WEB_HOST", "0.0.0.0")
DISABLE_WEB = _env_bool("DISABLE_WEB")
WEB_URL = (_env_str("WEB_URL") or f"http://127.0.0.1:{PORT}").rstrip("/")

# ---------------------------------------------------------------------------
# Pump detector
# ---------------------------------------------------------------------------
QUICK_THRESHOLD = _env_float("QUICK_THRESHOLD", 0.005)  # 0.5 %
PUMP_WINDOW_SEC = _env_int("PUMP_WINDOW_SEC", 60)
PUMP_REF_MAX_AGE_SEC = _env_int("PUMP_REF_MAX_AGE_SEC", 75)
PRICE_HISTORY_TTL_SEC = _env_int("PRICE_HISTORY_TTL_SEC", 180)
TRIGGER_COOLDOWN_SEC = _env_int("TRIGGER_COOLDOWN_SEC", 60)

# ---------------------------------------------------------------------------
# Market / analysis
# ---------------------------------------------------------------------------
MIN_VOLUME_USDT = _env_float("MIN_VOLUME_USDT", 2_000_000)
CONCURRENCY = _env_int("CONCURRENCY", 2)

KLINE_LIMIT_5M = _env_int("KLINE_LIMIT_5M", 200)
KLINE_LIMIT_15M = _env_int("KLINE_LIMIT_15M", 80)
KLINE_LIMIT_1H = _env_int("KLINE_LIMIT_1H", 100)
MAX_ACTIVE_SIGNALS = _env_int("MAX_ACTIVE_SIGNALS", 15)

# ---------------------------------------------------------------------------
# SMC
# ---------------------------------------------------------------------------
SMC_LOOKBACK = _env_int("SMC_LOOKBACK", 30)
SMC_SWEEP_BARS = _env_int("SMC_SWEEP_BARS", 20)
SMC_BOS_BARS = _env_int("SMC_BOS_BARS", 10)
SMC_OB_LOOKBACK = _env_int("SMC_OB_LOOKBACK", 10)
SMC_SWEEP_SCAN_BARS = _env_int("SMC_SWEEP_SCAN_BARS", 5)

# ---------------------------------------------------------------------------
# Indicator strategy
#
# Direction comes from the 15m/1h trend, not from the one-minute trigger.
# Indicators are calculated only on closed 5m candles, so they do not repaint.
# ---------------------------------------------------------------------------
INDICATOR_SCORE_THRESHOLD = _env_int("INDICATOR_SCORE_THRESHOLD", 6)
MIN_ADX = _env_float("MIN_ADX", 20.0)
MAX_RSI_UP = _env_float("MAX_RSI_UP", 70.0)
MIN_RSI_DOWN = _env_float("MIN_RSI_DOWN", 30.0)
MAX_ENTRY_ATR = _env_float("MAX_ENTRY_ATR", 0.8)
MAX_OB_ATR = _env_float("MAX_OB_ATR", 1.0)

# Comma-separated optional strategies (see strategies/registry.py).  Empty by
# default: only SMC and the indicator score model are active out of the box.
EXTRA_STRATEGIES = tuple(
    item.strip().lower()
    for item in _env_str("EXTRA_STRATEGIES").split(",")
    if item.strip()
)

# ---------------------------------------------------------------------------
# Risk model
#
# Stop = 1.5 ATR, TP1 = 2.25 ATR (1.5R), TP2 = 3.0 ATR (2R),
# TP3 = 3.75 ATR (2.5R).  TP1/TP2/TP3 are closed partially.
# ---------------------------------------------------------------------------
ATR_STOP_MULT = _env_float("ATR_STOP_MULT", 1.5)
TP1_ATR_MULT = _env_float("TP1_ATR_MULT", 2.25)
TP2_ATR_MULT = _env_float("TP2_ATR_MULT", 3.0)
TP3_ATR_MULT = _env_float("TP3_ATR_MULT", 3.75)
MAX_RISK_PCT = _env_float("MAX_RISK_PCT", 3.0)

TP1_CLOSE = _env_float("TP1_CLOSE", 0.5)
TP2_CLOSE = _env_float("TP2_CLOSE", 0.3)
TP3_CLOSE = _env_float("TP3_CLOSE", 0.2)

# Where the stop moves after TP1 is taken.  0.0 = classic breakeven
# (entry), 0.5 = halfway between entry and TP1 (locks part of the profit).
# The remaining position fraction is then closed at that stop price.
TP1_STOP_FRACTION = _env_float("TP1_STOP_FRACTION", 0.5)

# Volume component threshold: the score point fires only on a real burst.
# Evidence: x1.5-2 spikes were net-zero, the edge starts at x2+.
VOLUME_SPIKE_MIN = _env_float("VOLUME_SPIKE_MIN", 2.0)

MIN_RR_RATIO = _env_float("MIN_RR_RATIO", 1.2)
SIGNAL_TTL_HOURS = _env_float("SIGNAL_TTL_HOURS", 8)

# ---------------------------------------------------------------------------
# Signal throttling
# ---------------------------------------------------------------------------
PER_SYMBOL_COOLDOWN_MIN = _env_int("PER_SYMBOL_COOLDOWN_MIN", 30)
GLOBAL_SIGNAL_COOLDOWN_SEC = _env_int("GLOBAL_SIGNAL_COOLDOWN_SEC", 60)
MAX_SIGNALS_PER_HOUR = _env_int("MAX_SIGNALS_PER_HOUR", 10)


def _parse_pause_hours(value: str) -> frozenset:
    """Parse "2-5,13" / "22-8" into a set of UTC hours (empty disables)."""
    hours: set[int] = set()
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            try:
                start, end = part.split("-", 1)
                start, end = int(start), int(end)
            except ValueError:
                continue
            if start <= end:
                hours.update(range(start, end + 1))
            else:
                # Wrap around midnight, e.g. "22-8".
                hours.update(range(start, 24))
                hours.update(range(0, end + 1))
        else:
            try:
                hours.add(int(part))
            except ValueError:
                continue
    return frozenset(hour for hour in hours if 0 <= hour <= 23)


# New signal analysis is paused during hours with a historically negative
# edge.  Narrowed 25.12.2026 to pure Asia (00-07 UTC): the 1-year pump
# backtest confirmed Asia -2.9R while Europe (+12.3R, PF 3.46) and the US
# session are positive - the old wide mask (22-8,13) was blocking the
# first Europe hour and the US after-hours that the data says are fine.
# Active signals keep being tracked during the pause; only new entries
# are blocked.  Profiles (stocks/commodities/crypto 1d) are not affected.
SIGNAL_PAUSE_HOURS_UTC = _parse_pause_hours(
    _env_str("SIGNAL_PAUSE_HOURS_UTC", "0-7")
)

# Markets the user does not touch on Sat/Sun (synth instruments are thin
# or closed, crypto weekend pumps are untradable for a Mon-Fri user, and
# the backtests show nothing is lost: commodities/stocks have ~zero
# weekend edge and crypto-1d loses ~0.6R/year).  Active signals opened
# on Friday keep being tracked through the weekend.
TRADE_WEEKENDS = _env_bool("TRADE_WEEKENDS", False)

# --- Демо-исполнение (BingX VST или Upscale) ---
# off = только сигналы в Telegram (как раньше).
# demo = каждый сигнал автоматически открывается на ДЕМО-счете BingX
# (VST, виртуальные деньги, домен open-api-vst.bingx.com).
# upscale = исполнение на демо-челлендже Upscale (upscale.trade) через
# его публичный API; нужен демо-счёт с опцией API Trading и ключ
# из «Настройки API и MCP». Реальная торговля не поддерживается кодом.
TRADE_MODE = _env_str("TRADE_MODE", "off").strip().lower()
BINGX_API_KEY = _env_str("BINGX_API_KEY", "")
BINGX_API_SECRET = _env_str("BINGX_API_SECRET", "")
UPSCALE_API_KEY = _env_str("UPSCALE_API_KEY", "")
# Конкретный счёт Upscale для исполнения (пусто = первый активный с API Trading)
UPSCALE_ACCOUNT_ID = _env_str("UPSCALE_ACCOUNT_ID", "")

# The human behind the signals.  Signals that need a quick manual entry
# (pump scalps, 1h intraday) are only sent while the user is awake and
# can act; slow profiles (4h/1d with week-long entry windows) arrive
# anytime.  Hours are MSK, converted to UTC (MSK = UTC+3).
# Default: 08:00-23:00 MSK = 05:00-20:00 UTC.
USER_ACTIVE_MSK = _env_str("USER_ACTIVE_MSK", "8-23")
USER_ACTIVE_HOURS_UTC = frozenset(
    (hour - 3) % 24 for hour in _parse_pause_hours(USER_ACTIVE_MSK)
)

# ---------------------------------------------------------------------------
# Position sizing for manual copying (shown in signals; 0 hides the block)
# ---------------------------------------------------------------------------
DEPOSIT_USDT = _env_float("DEPOSIT_USDT", 0.0)
RISK_PER_TRADE_PCT = _env_float("RISK_PER_TRADE_PCT", 1.0)
LIQ_BUFFER = _env_float("LIQ_BUFFER", 1.5)

# ---------------------------------------------------------------------------
# Instrument whitelist (metals / indices / majors)
# ---------------------------------------------------------------------------
# When set, the bot monitors ONLY these symbols (gold, silver, Nasdaq
# synthetics, majors).  Empty = auto by volume as before.  A bleeding
# segment is cut by editing one env line, no code deploy.
SYMBOLS_WHITELIST = tuple(
    item.strip().upper()
    for item in _env_str("SYMBOLS_WHITELIST", "").split(",")
    if item.strip()
)

# Bandwidth guard: when set, every web path except /health and /robots.txt
# requires ?token=... or the bt_token cookie.  The Telegram chart button
# carries the token in its link and the chart page plants the cookie for
# subresources (static, candle polling).  Public crawlers get a tiny 403.
WEB_TOKEN = _env_str("WEB_TOKEN", "")

# ---------------------------------------------------------------------------
# Cross-exchange sanity check
# ---------------------------------------------------------------------------
# A pump that exists only on BingX (thin order book, manipulation, data
# glitch) is not a real market move.  Each trigger is compared with the
# Binance price; a difference above this percent rejects the signal.
# 0 disables the check; symbols missing on Binance are never blocked.
CROSS_CHECK_MAX_DIFF_PCT = _env_float("CROSS_CHECK_MAX_DIFF_PCT", 0.4)

# ---------------------------------------------------------------------------
# Daily digest
# ---------------------------------------------------------------------------
# At this UTC hour the bot sends the owner a Telegram digest: epoch summary,
# per-strategy table, shadow progress and the cumulative R curve as a photo.
# 21:00 MSK = 18:00 UTC.  Set to -1 to disable.
DIGEST_HOUR_UTC = _env_int("DIGEST_HOUR_UTC", 18)

# ---------------------------------------------------------------------------
# Signal horizons (visual separation in Telegram)
# ---------------------------------------------------------------------------
# Each trading profile belongs to one horizon.  The horizon determines the
# message style, the stats grouping and the mental mode of the reader.
# scalp    = minutes to hours   (5m TF, TTL 8h)    -> ⚡
# intraday = hours to days      (1h TF, TTL 48h)   -> 📊
# swing    = days to weeks      (4h/1d TF, TTL 7d) -> 🐢
SIGNAL_HORIZONS = ("scalp", "intraday", "swing")

HORIZON_BADGES = {
    "scalp": "⚡ <b>СКАЛЬП</b>",
    "intraday": "📊 <b>ИНТРАДЕЙ</b>",
    "swing": "🐢 <b>СВИНГ</b>",
}

# ---------------------------------------------------------------------------
# Win-stop after TP2 (per-strategy trade management)
# ---------------------------------------------------------------------------
# After TP2 the stop trails to this fraction between entry and TP2
# (0.5 = halfway = +1R lock on the remaining 20%).  0 disables.
TP2_STOP_FRACTION = _env_float("TP2_STOP_FRACTION", 0.5)


def resolve_exit_fractions(strategy: str) -> tuple:
    """(tp1_stop_fraction, tp2_stop_fraction) for a strategy label.

    Labels look like ``indicator``, ``smc``, ``extra:name``.
    Each kind can override the global default with its own env var, so a
    week-test can give every strategy its own exit management.
    """
    kind = (strategy or "indicator").split(":", 1)[0]
    tp1 = {
        "indicator": _env_float("EXIT_TP1_STOP_INDICATOR", TP1_STOP_FRACTION),
        "smc": _env_float("EXIT_TP1_STOP_SMC", TP1_STOP_FRACTION),
        "extra": _env_float("EXIT_TP1_STOP_EXTRA", TP1_STOP_FRACTION),
    }.get(kind, TP1_STOP_FRACTION)
    tp2 = {
        "indicator": _env_float("EXIT_TP2_STOP_INDICATOR", TP2_STOP_FRACTION),
        "smc": _env_float("EXIT_TP2_STOP_SMC", TP2_STOP_FRACTION),
        "extra": _env_float("EXIT_TP2_STOP_EXTRA", TP2_STOP_FRACTION),
    }.get(kind, TP2_STOP_FRACTION)
    return tp1, tp2

# ---------------------------------------------------------------------------
# Shadow mode / signal DNA
# ---------------------------------------------------------------------------
# Shadow mode evaluates the full pipeline and logs would-be signals without
# sending them to Telegram or adding them to the tracker.
SHADOW_MODE = _env_bool("SHADOW_MODE", False)

# Multi-horizon profiles (stocks 1h / commodities 4h / crypto 1d) scanned
# on candle closes by core.profile.  The pump-scalp pipeline is separate
# and always on.
PROFILES_ENABLED = _env_bool("PROFILES_ENABLED", True)
# Optional JSONL journal with features of every analysed trigger.  Disabled by
# default; enable when collecting live signal DNA.
SIGNAL_JOURNAL = _env_bool("SIGNAL_JOURNAL", False)
SIGNAL_JOURNAL_FILE = _env_path(
    "SIGNAL_JOURNAL_FILE", BASE_DIR / "signal_journal.jsonl"
)

# ---------------------------------------------------------------------------
# Files / exchange
# ---------------------------------------------------------------------------
STATS_FILE = _env_path("STATS_FILE", BASE_DIR / "stats.json")
ACTIVE_SIGNALS_FILE = _env_path(
    "ACTIVE_SIGNALS_FILE", BASE_DIR / "active_signals.json"
)

BINGX_WS_URL = _env_str(
    "BINGX_WS_URL", "wss://open-api-swap.bingx.com/swap-market"
)
BINGX_BASE = _env_str("BINGX_BASE", "https://open-api.bingx.com")

# Experimental private trading module.  It is intentionally disabled and is
# not called anywhere in the signal pipeline.
# The legacy live-trading module (core/trade.py, ENABLE_TRADING) was removed
# 25.12.2026: execution exists only for demo environments (BingX VST and
# Upscale demo challenges).  Real-money trading is not supported by code.


def validate_config(*, require_telegram: bool = True) -> None:
    """Validate settings and raise RuntimeError with a readable list.

    Kept out of module import so tests and tooling can import ``config``
    without real credentials.
    """
    problems: list[str] = list(CONFIG_ERRORS)

    if TRADE_MODE not in ("off", "demo", "upscale"):
        problems.append("TRADE_MODE должен быть off, demo или upscale")
    if TRADE_MODE == "demo" and not (BINGX_API_KEY and BINGX_API_SECRET):
        problems.append(
            "TRADE_MODE=demo требует BINGX_API_KEY и BINGX_API_SECRET "
            "(ключ с разрешением Perpetual Futures)"
        )
    if TRADE_MODE == "upscale" and not UPSCALE_API_KEY:
        problems.append(
            "TRADE_MODE=upscale требует UPSCALE_API_KEY (создать: "
            "Upscale → Настройки → Настройки API и MCP → API-ключи; "
            "счёт должен иметь опцию API Trading)"
        )

    if require_telegram:
        if not TELEGRAM_TOKEN:
            problems.append("TELEGRAM_TOKEN не задан (см. .env.example)")
        elif not re.fullmatch(
            r"\d{6,12}:[A-Za-z0-9_-]{20,}", TELEGRAM_TOKEN
        ):
            problems.append(
                "TELEGRAM_TOKEN имеет неверный формат. Ожидается "
                "«123456789:AA...» без кавычек и пробелов"
            )
        if USER_ID is None:
            problems.append(
                "USER_ID не задан или не является числом (см. .env.example)"
            )

    fractions = TP1_CLOSE + TP2_CLOSE + TP3_CLOSE
    if abs(fractions - 1.0) > 1e-9:
        problems.append(
            "TP1_CLOSE + TP2_CLOSE + TP3_CLOSE должны давать 1.0, "
            f"сейчас {fractions:g}"
        )
    if min(TP1_CLOSE, TP2_CLOSE, TP3_CLOSE) <= 0:
        problems.append("TP1_CLOSE / TP2_CLOSE / TP3_CLOSE должны быть > 0")

    if ATR_STOP_MULT <= 0:
        problems.append("ATR_STOP_MULT должен быть > 0")
    if not (ATR_STOP_MULT < TP1_ATR_MULT < TP2_ATR_MULT < TP3_ATR_MULT):
        problems.append("Должно выполняться ATR_STOP_MULT < TP1 < TP2 < TP3")
    if not (0 < MAX_RISK_PCT <= 10):
        problems.append("MAX_RISK_PCT должен быть больше 0 и не больше 10")
    if not (0 <= MIN_RSI_DOWN < MAX_RSI_UP <= 100):
        problems.append(
            "Должно выполняться 0 <= MIN_RSI_DOWN < MAX_RSI_UP <= 100"
        )
    if MIN_ADX < 0:
        problems.append("MIN_ADX не может быть отрицательным")
    if MAX_ENTRY_ATR <= 0 or MAX_OB_ATR <= 0:
        problems.append("MAX_ENTRY_ATR и MAX_OB_ATR должны быть > 0")

    rr1 = TP1_ATR_MULT / ATR_STOP_MULT if ATR_STOP_MULT else 0
    if MIN_RR_RATIO <= 0:
        problems.append("MIN_RR_RATIO должен быть > 0")
    elif rr1 + 1e-9 < MIN_RR_RATIO:
        problems.append(
            f"RR до TP1 = {rr1:.2f}, это меньше MIN_RR_RATIO={MIN_RR_RATIO:.2f}"
        )

    if SIGNAL_TTL_HOURS <= 0:
        problems.append("SIGNAL_TTL_HOURS должен быть > 0")
    if not (0.0 <= TP1_STOP_FRACTION <= 1.0):
        problems.append("TP1_STOP_FRACTION должен быть в диапазоне 0..1")
    if RISK_PER_TRADE_PCT <= 0 or RISK_PER_TRADE_PCT > 10:
        problems.append("RISK_PER_TRADE_PCT должен быть в диапазоне 0..10")
    if DEPOSIT_USDT < 0:
        problems.append("DEPOSIT_USDT не может быть отрицательным")
    if LIQ_BUFFER < 1:
        problems.append("LIQ_BUFFER должен быть >= 1")
    if CROSS_CHECK_MAX_DIFF_PCT < 0:
        problems.append("CROSS_CHECK_MAX_DIFF_PCT не может быть отрицательным")
    if not (0.0 <= TP2_STOP_FRACTION <= 1.0):
        problems.append("TP2_STOP_FRACTION должен быть в диапазоне 0..1")
    if not (-1 <= DIGEST_HOUR_UTC <= 23):
        problems.append("DIGEST_HOUR_UTC должен быть -1..23")
    if MAX_SIGNALS_PER_HOUR <= 0:
        problems.append("MAX_SIGNALS_PER_HOUR должен быть > 0")
    if MAX_ACTIVE_SIGNALS <= 0:
        problems.append("MAX_ACTIVE_SIGNALS должен быть > 0")
    if CONCURRENCY <= 0:
        problems.append("CONCURRENCY должен быть > 0")
    if KLINE_LIMIT_5M < 35:
        problems.append("KLINE_LIMIT_5M должен быть >= 35")
    if KLINE_LIMIT_15M < 60:
        problems.append("KLINE_LIMIT_15M должен быть >= 60")
    if KLINE_LIMIT_1H < 60:
        problems.append("KLINE_LIMIT_1H должен быть >= 60")
    if QUICK_THRESHOLD <= 0:
        problems.append("QUICK_THRESHOLD должен быть > 0")
    if PUMP_WINDOW_SEC <= 0:
        problems.append("PUMP_WINDOW_SEC должен быть > 0")
    if PUMP_REF_MAX_AGE_SEC < PUMP_WINDOW_SEC:
        problems.append(
            "PUMP_REF_MAX_AGE_SEC не может быть меньше PUMP_WINDOW_SEC"
        )
    if GLOBAL_SIGNAL_COOLDOWN_SEC < 0:
        problems.append("GLOBAL_SIGNAL_COOLDOWN_SEC не может быть отрицательным")
    if PER_SYMBOL_COOLDOWN_MIN < 0:
        problems.append("PER_SYMBOL_COOLDOWN_MIN не может быть отрицательным")
    if not (1 <= PORT <= 65535):
        problems.append("PORT должен быть в диапазоне 1..65535")
    if not WEB_URL.startswith(("http://", "https://")):
        problems.append("WEB_URL должен начинаться с http:// или https://")

    if EXTRA_STRATEGIES:
        try:
            from strategies.registry import EXTRA_STRATEGIES_MAP
        except Exception as exc:  # pragma: no cover - import guard
            problems.append(f"Не удалось загрузить EXTRA_STRATEGIES: {exc}")
        else:
            unknown = [
                name for name in EXTRA_STRATEGIES if name not in EXTRA_STRATEGIES_MAP
            ]
            if unknown:
                problems.append(
                    "Неизвестные EXTRA_STRATEGIES: "
                    + ", ".join(unknown)
                    + ". Доступно: "
                    + ", ".join(sorted(EXTRA_STRATEGIES_MAP))
                )

    if problems:
        raise RuntimeError("Ошибка конфигурации:\n- " + "\n- ".join(problems))
