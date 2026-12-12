import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from config import SIGNAL_JOURNAL, SIGNAL_JOURNAL_FILE

logger = logging.getLogger(__name__)

_MAX_BYTES = 5 * 1024 * 1024


def _rotate(path: Path) -> None:
    try:
        if path.exists() and path.stat().st_size >= _MAX_BYTES:
            backup = path.with_name(path.name + ".1")
            os.replace(path, backup)
    except OSError as exc:
        logger.debug("Не удалось ротировать журнал сигналов: %s", exc)


def _session_name(hour: int) -> str:
    """Trading session tag by UTC hour, for journal breakdowns."""
    if 0 <= hour < 8:
        return "asia"
    if 8 <= hour < 14:
        return "europe"
    return "us"


def _append(payload: dict) -> None:
    if not SIGNAL_JOURNAL:
        return
    path = Path(SIGNAL_JOURNAL_FILE)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _rotate(path)
        with path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception as exc:  # journal must never break the signal pipeline
        logger.warning("Не удалось записать журнал сигналов: %s", exc)


def record_decision(
    candidate,
    kind: str | None,
    reason: str,
    selected: bool,
) -> None:
    """Persist one analysed trigger as a JSON line.

    This is the live counterpart of ``backtest_results/signals.csv``: the same
    features are stored for accepted and rejected setups, so the filters can
    be reviewed later without guessing.
    """
    if not SIGNAL_JOURNAL:
        return
    context = candidate.context or {}
    levels = candidate.levels or {}
    indicator = candidate.indicator or {}
    smc = candidate.smc or {}
    ob = smc.get("ob") or {}
    payload = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "candidate_time": (
            candidate.time.isoformat()
            if isinstance(candidate.time, datetime)
            else str(candidate.time)
        ),
        "session": _session_name(datetime.now(timezone.utc).hour),
        "symbol": candidate.symbol,
        "price": candidate.price,
        "bias": candidate.bias,
        "selected": bool(selected),
        "kind": kind or "",
        "reason": reason,
        "ema20": context.get("ema20"),
        "atr": context.get("atr"),
        "rsi": context.get("rsi"),
        "adx": context.get("adx"),
        "distance_atr": candidate.distance_atr,
        "stop": levels.get("stop"),
        "tp1": levels.get("tp1"),
        "tp2": levels.get("tp2"),
        "tp3": levels.get("tp3"),
        "risk_pct": levels.get("risk_pct"),
        "rr1": levels.get("rr1"),
        "score": indicator.get("score"),
        "smc": bool(candidate.smc),
        "ob_low": ob.get("low"),
        "ob_high": ob.get("high"),
    }
    _append(payload)


def record_rejection(
    symbol: str,
    price: float,
    reason: str,
    detail: dict | None = None,
) -> None:
    """Persist a pre-analysis rejection (e.g. a false exchange-local pump)."""
    if not SIGNAL_JOURNAL:
        return
    payload = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": "rejection",
        "symbol": symbol,
        "price": price,
        "reason": reason,
    }
    if detail:
        payload.update(detail)
    _append(payload)


def record_htf_context(
    symbol: str,
    price: float,
    kind: str,
    context: dict | None,
) -> None:
    """Passive HTF-imbalance context of one champion entry (step 1:
    measure only, no trading logic changes)."""
    if not SIGNAL_JOURNAL:
        return
    if not context:
        return
    payload = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": "htf_context",
        "session": _session_name(datetime.now(timezone.utc).hour),
        "symbol": symbol,
        "kind": kind,
        "price": price,
    }
    payload.update(context)
    _append(payload)


def record_outcome(
    signal_id: str,
    symbol: str,
    direction: str,
    status: str,
    pnl_r: float,
    entry: float,
    strategy: str = "",
) -> None:
    if not SIGNAL_JOURNAL:
        return
    payload = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": "outcome",
        "signal_id": signal_id,
        "symbol": symbol,
        "direction": direction,
        "strategy": strategy,
        "status": status,
        "pnl_r": round(float(pnl_r), 6),
        "entry": entry,
    }
    _append(payload)
