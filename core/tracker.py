import json
import logging
import os
import shutil
import uuid
from datetime import datetime, timedelta
from typing import Any

from config import (
    ACTIVE_SIGNALS_FILE,
    MAX_ACTIVE_SIGNALS,
    SIGNAL_TTL_HOURS,
    STATS_FILE,
    TP1_CLOSE,
    TP1_STOP_FRACTION,
    TP2_CLOSE,
    TP2_STOP_FRACTION,
    TP3_CLOSE,
    resolve_exit_fractions,
)
from bot.formatting import (
    counts_line,
    metric_row,
    outcome_notice,
    tp1_notice,
)
from core.journal import record_outcome

logger = logging.getLogger(__name__)

_STATS_DEFAULTS = {
    "total": 0,
    "win": 0,
    "loss": 0,
    "be": 0,
    "expired": 0,
    "pending": 0,
    "total_pnl_r": 0.0,
}


def _new_stats() -> dict[str, Any]:
    return dict(_STATS_DEFAULTS)


class SignalTracker:
    """Tracks virtual trades and persists both stats and active signals.

    The previous version lost all active signals on restart while leaving
    ``pending`` in stats.json forever.  Here active signals are stored in a
    separate JSON file, restored on start, and reconciled with candles by the
    caller.
    """

    def __init__(
        self,
        stats_file: str | None = None,
        active_file: str | None = None,
    ):
        self.stats_file = stats_file or STATS_FILE
        self.active_file = active_file or ACTIVE_SIGNALS_FILE
        self.active_signals: dict[str, dict[str, Any]] = {}
        self.global_stats = self._load_stats()
        self.session_stats = _new_stats()
        self.session_started_at = datetime.now()
        self._notify = None

        self._load_active_signals()
        self._migrate_orphan_pending()

    def set_notify(self, notify) -> None:
        """Attach a sync ``callback(text)`` for Telegram follow-ups.

        The tracker itself stays free of aiogram: the callback only
        schedules the actual send on the running event loop.
        """
        self._notify = notify

    def _push(self, text: str) -> None:
        if self._notify is None:
            return
        try:
            self._notify(text)
        except Exception as exc:  # follow-ups must never break tracking
            logger.warning("Не удалось отправить уведомление: %s", exc)

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _load_stats(self) -> dict[str, Any]:
        stats = _new_stats()
        strategies: dict[str, Any] = {}
        horizons: dict[str, Any] = {}
        loaded: dict | None = None
        if os.path.exists(self.stats_file):
            try:
                with open(self.stats_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    stats.update(
                        {k: loaded[k] for k in _STATS_DEFAULTS if k in loaded}
                    )
                    raw = loaded.get("strategies")
                    if isinstance(raw, dict):
                        for name, item in raw.items():
                            if isinstance(item, dict):
                                bucket = _new_stats()
                                bucket.update(
                                    {
                                        key: item[key]
                                        for key in _STATS_DEFAULTS
                                        if key in item
                                    }
                                )
                                strategies[str(name)] = bucket
            except Exception as exc:
                logger.error("Ошибка загрузки статистики: %s", exc)
        # Per-strategy PnL counters: every "indicator" (indicator / smc /
        # optional strategies) tracks its own outcome mix.
        self.strategy_stats = strategies
        # Per-horizon counters: scalp / intraday / swing.
        self.horizon_stats: dict[str, Any] = self._load_horizon_stats(loaded)
        return stats

    @staticmethod
    def _load_horizon_stats(loaded: dict | None) -> dict[str, Any]:
        horizons: dict[str, Any] = {}
        raw = (loaded or {}).get("horizons")
        if isinstance(raw, dict):
            for name, item in raw.items():
                if isinstance(item, dict):
                    bucket = _new_stats()
                    bucket.update(
                        {k: item[k] for k in _STATS_DEFAULTS if k in item}
                    )
                    horizons[str(name)] = bucket
        return horizons

    def _horizon_bucket(self, horizon: str) -> dict[str, Any]:
        name = horizon if horizon in ("scalp", "intraday", "swing") else "scalp"
        bucket = self.horizon_stats.get(name)
        if bucket is None:
            bucket = _new_stats()
            self.horizon_stats[name] = bucket
        return bucket

    def _migrate_orphan_pending(self) -> None:
        """Clean up ``pending`` left by versions without active-signal storage."""
        real_pending = len(self.active_signals)
        stats_pending = int(self.global_stats.get("pending", 0))

        if real_pending == 0 and stats_pending > 0:
            # No active signal file (or it contains nothing), so those pending
            # trades can never be resolved.  Keep the history honest.
            self._backup_stats()
            self.global_stats["expired"] = int(
                self.global_stats.get("expired", 0)
            ) + stats_pending
            self.global_stats["pending"] = 0
            self._save_stats()
            logger.warning(
                "Миграция статистики: %s старых pending помечены как expired "
                "(активные сигналы в прошлой версии не сохранялись)",
                stats_pending,
            )
            return

        if stats_pending != real_pending:
            excess = stats_pending - real_pending
            if excess > 0:
                # Some pending entries have no corresponding active signal.
                self.global_stats["expired"] = int(
                    self.global_stats.get("expired", 0)
                ) + excess
            self.global_stats["pending"] = real_pending
            self._save_stats()
            logger.info(
                "Статистика: pending исправлен на %s по active_signals.json",
                real_pending,
            )

        if real_pending and int(self.global_stats.get("total", 0)) < real_pending:
            self.global_stats["total"] = real_pending
            self._save_stats()

    def _backup_stats(self) -> None:
        if not os.path.exists(self.stats_file):
            return
        backup = f"{self.stats_file}.bak"
        try:
            shutil.copy2(self.stats_file, backup)
            logger.info("Резервная копия статистики: %s", backup)
        except Exception as exc:
            logger.warning("Не удалось сделать backup статистики: %s", exc)

    def _atomic_write(self, path: str, data: Any) -> None:
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        tmp = f"{path}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception as exc:
            logger.error("Ошибка записи %s: %s", path, exc)
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass

    def _save_stats(self) -> None:
        payload = dict(self.global_stats)
        payload["strategies"] = self.strategy_stats
        payload["horizons"] = self.horizon_stats
        self._atomic_write(self.stats_file, payload)

    def _save_active(self) -> None:
        serializable = {
            symbol: self._serialize_signal(sig)
            for symbol, sig in self.active_signals.items()
            if sig.get("status") == "ACTIVE"
        }
        self._atomic_write(self.active_file, serializable)

    @staticmethod
    def _serialize_signal(sig: dict[str, Any]) -> dict[str, Any]:
        out = dict(sig)
        for key in ("opened_at", "expires_at", "time"):
            value = out.get(key)
            if isinstance(value, datetime):
                out[key] = value.isoformat()
        return out

    def _load_active_signals(self) -> None:
        if not os.path.exists(self.active_file):
            return
        try:
            with open(self.active_file, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as exc:
            logger.error("Ошибка загрузки активных сигналов: %s", exc)
            return

        if not isinstance(raw, dict):
            logger.error("active_signals.json должен содержать объект")
            return

        for symbol, sig in raw.items():
            try:
                if not isinstance(sig, dict):
                    continue
                if sig.get("status", "ACTIVE") != "ACTIVE":
                    continue
                normalized = self._normalize_loaded_signal(symbol, sig)
                if normalized:
                    self.active_signals[symbol] = normalized
            except Exception as exc:
                logger.warning("Пропущен битый активный сигнал %s: %s", symbol, exc)

        if self.active_signals:
            logger.info(
                "Восстановлено активных сигналов: %s (%s)",
                len(self.active_signals),
                ", ".join(sorted(self.active_signals)),
            )

    def _normalize_loaded_signal(
        self, symbol: str, sig: dict[str, Any]
    ) -> dict[str, Any] | None:
        direction = sig.get("direction")
        if direction not in ("UP", "DOWN"):
            return None

        entry = float(sig["entry"])
        stop = float(sig["stop"])
        tp1 = float(sig["tp1"])
        tp2 = float(sig["tp2"])
        tp3 = float(sig["tp3"])
        # After TP1 the stop is moved to entry, so abs(entry-stop) is zero.
        # The original risk is persisted separately and must be restored.
        risk = float(sig.get("risk") or 0.0)
        if risk <= 0:
            risk = abs(entry - stop)
        if risk <= 0:
            return None

        if entry <= 0 or min(tp1, tp2, tp3) <= 0:
            return None
        # A fresh signal must have its stop on the losing side of entry.
        # After TP1 the stop trails into profit (classic BE or part-way to
        # TP1), so a tp1_hit signal may legitimately sit past the entry.
        tp1_hit = bool(sig.get("tp1_hit"))
        if direction == "UP":
            if not (tp1 < tp2 < tp3):
                return None
            if stop > entry and not tp1_hit:
                return None
        else:
            if not (tp1 > tp2 > tp3):
                return None
            if stop < entry and not tp1_hit:
                return None

        now = datetime.now()
        opened_at = self._parse_dt(sig.get("opened_at")) or now
        expires_at = self._parse_dt(sig.get("expires_at")) or (
            opened_at + timedelta(hours=SIGNAL_TTL_HOURS)
        )

        return {
            "id": sig.get("id") or uuid.uuid4().hex[:12],
            "strategy": str(sig.get("strategy") or "indicator"),
            "tp1_stop_fraction": float(
                sig.get("tp1_stop_fraction")
                if sig.get("tp1_stop_fraction") is not None
                else resolve_exit_fractions(str(sig.get("strategy") or ""))[0]
            ),
            "tp2_stop_fraction": float(
                sig.get("tp2_stop_fraction")
                if sig.get("tp2_stop_fraction") is not None
                else resolve_exit_fractions(str(sig.get("strategy") or ""))[1]
            ),
            "direction": direction,
            "entry": entry,
            "stop": stop,
            "tp1": tp1,
            "tp2": tp2,
            "tp3": tp3,
            "risk": risk,
            "r1": abs(tp1 - entry) / risk,
            "r2": abs(tp2 - entry) / risk,
            "r3": abs(tp3 - entry) / risk,
            "tp1_hit": bool(sig.get("tp1_hit")),
            "tp2_hit": bool(sig.get("tp2_hit")),
            "tp3_hit": bool(sig.get("tp3_hit")),
            "realized_r": float(sig.get("realized_r", 0.0)),
            "closed_fraction": float(sig.get("closed_fraction", 0.0)),
            "opened_at": opened_at,
            "expires_at": expires_at,
            "last_price": float(sig.get("last_price", entry)),
            "last_kline_time": int(sig.get("last_kline_time", 0) or 0),
            "status": "ACTIVE",
        }

    @staticmethod
    def _parse_dt(value: Any) -> datetime | None:
        if isinstance(value, datetime):
            return value
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError:
                return None
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone().replace(tzinfo=None)
            return parsed
        return None

    # ------------------------------------------------------------------
    # Signals
    # ------------------------------------------------------------------
    def _strategy_bucket(self, strategy: str) -> dict[str, Any]:
        """Counters of one strategy; created on first use."""
        name = strategy or "indicator"
        bucket = self.strategy_stats.get(name)
        if bucket is None:
            bucket = _new_stats()
            self.strategy_stats[name] = bucket
        return bucket

    def has_active_signal(self, symbol: str) -> bool:
        return symbol in self.active_signals

    @property
    def active_count(self) -> int:
        return len(self.active_signals)

    def add_signal(
        self,
        symbol: str,
        direction: str,
        entry: float,
        tp1: float,
        tp2: float,
        tp3: float,
        stop: float,
        strategy: str = "indicator",
        horizon: str = "scalp",
        ttl_hours: float | None = None,
    ) -> bool:
        if self.has_active_signal(symbol):
            return False
        if self.active_count >= MAX_ACTIVE_SIGNALS:
            logger.warning(
                "Сигнал %s пропущен: уже %s активных (MAX_ACTIVE_SIGNALS)",
                symbol,
                self.active_count,
            )
            return False
        if direction not in ("UP", "DOWN"):
            return False

        entry = float(entry)
        stop = float(stop)
        tp1, tp2, tp3 = float(tp1), float(tp2), float(tp3)
        risk = abs(entry - stop)
        if risk <= 0 or entry <= 0:
            logger.warning("Сигнал %s пропущен: некорректный risk", symbol)
            return False

        if direction == "UP":
            valid_levels = stop < entry < tp1 < tp2 < tp3
        else:
            valid_levels = stop > entry > tp1 > tp2 > tp3
        if not valid_levels:
            logger.warning(
                "Сигнал %s пропущен: уровни не соответствуют направлению %s",
                symbol,
                direction,
            )
            return False

        now = datetime.now()
        tp1_stop_fraction, tp2_stop_fraction = resolve_exit_fractions(strategy)
        signal = {
            "id": uuid.uuid4().hex[:12],
            "strategy": strategy or "indicator",
            "horizon": horizon if horizon in ("scalp", "intraday", "swing") else "scalp",
            "tp1_stop_fraction": tp1_stop_fraction,
            "tp2_stop_fraction": tp2_stop_fraction,
            "direction": direction,
            "entry": entry,
            "stop": stop,
            "tp1": tp1,
            "tp2": tp2,
            "tp3": tp3,
            "risk": risk,
            "r1": abs(tp1 - entry) / risk,
            "r2": abs(tp2 - entry) / risk,
            "r3": abs(tp3 - entry) / risk,
            "tp1_hit": False,
            "tp2_hit": False,
            "tp3_hit": False,
            "realized_r": 0.0,
            "closed_fraction": 0.0,
            "opened_at": now,
            "expires_at": now
            + timedelta(hours=ttl_hours or SIGNAL_TTL_HOURS),
            "last_price": entry,
            "last_kline_time": int(now.timestamp() * 1000),
            "status": "ACTIVE",
        }

        self.active_signals[symbol] = signal
        bucket = self._strategy_bucket(signal["strategy"])
        bucket["total"] += 1
        bucket["pending"] += 1
        hb = self._horizon_bucket(signal["horizon"])
        hb["total"] += 1
        hb["pending"] += 1
        self.global_stats["total"] += 1
        self.global_stats["pending"] += 1
        self.session_stats["total"] += 1
        self.session_stats["pending"] += 1
        self._save_stats()
        self._save_active()
        logger.info(
            "Трекер: сигнал %s (%s) entry=%.8g stop=%.8g tp1=%.8g id=%s",
            symbol,
            direction,
            entry,
            stop,
            tp1,
            signal["id"],
        )
        return True

    def remove_signal(self, symbol: str) -> bool:
        """Rollback a signal that was registered but could not be delivered."""
        sig = self.active_signals.pop(symbol, None)
        if not sig:
            return False
        bucket = self._strategy_bucket(str(sig.get("strategy") or "indicator"))
        bucket["total"] = max(0, int(bucket["total"]) - 1)
        bucket["pending"] = max(0, int(bucket["pending"]) - 1)
        self.global_stats["total"] = max(0, int(self.global_stats["total"]) - 1)
        self.global_stats["pending"] = max(
            0, int(self.global_stats["pending"]) - 1
        )
        self.session_stats["total"] = max(
            0, int(self.session_stats["total"]) - 1
        )
        self.session_stats["pending"] = max(
            0, int(self.session_stats["pending"]) - 1
        )
        self._save_stats()
        self._save_active()
        logger.warning("Сигнал %s отменён: не удалось отправить", symbol)
        return True

    def update_price(self, symbol: str, price: float) -> None:
        sig = self.active_signals.get(symbol)
        if not sig or sig.get("status") != "ACTIVE":
            return
        if price <= 0:
            return
        sig["last_price"] = float(price)
        if self._process_price(sig, float(price)):
            self._save_active()

    def update_candle(
        self,
        symbol: str,
        open_price: float,
        high: float,
        low: float,
        close: float,
        candle_time_ms: int | None = None,
    ) -> None:
        """Process a finished candle, including its wicks.

        We do not know the exact intrabar path, so a simple rule is used:
        bullish candle -> low first, then high; bearish candle -> high first,
        then low.  This is an approximation, but it catches wicks that the
        lastPrice stream can miss.
        """
        sig = self.active_signals.get(symbol)
        if not sig or sig.get("status") != "ACTIVE":
            return
        if min(open_price, high, low, close) <= 0:
            return

        sig["last_price"] = float(close)

        changed = False
        if candle_time_ms is not None and candle_time_ms > int(
            sig.get("last_kline_time", 0)
        ):
            sig["last_kline_time"] = int(candle_time_ms)
            changed = True

        if close >= open_price:
            path = [open_price, low, high, close]
        else:
            path = [open_price, high, low, close]

        for price in path:
            if sig.get("status") != "ACTIVE":
                break
            if self._process_price(sig, float(price)):
                changed = True

        if changed:
            self._save_active()

    def _process_price(self, sig: dict[str, Any], price: float) -> bool:
        if sig.get("status") != "ACTIVE":
            return False

        now = datetime.now()
        expires_at = sig.get("expires_at")
        if isinstance(expires_at, datetime) and now >= expires_at:
            self._expire_signal(sig, price)
            return True

        is_up = sig["direction"] == "UP"
        stop_hit = price <= sig["stop"] if is_up else price >= sig["stop"]

        # After TP1 the stop trails: at entry (classic BE) or part-way to
        # TP1.  The remaining fraction closes at the stop price, so the
        # rescued trade banks the trailing profit on top of realized_r.
        if stop_hit:
            if sig["tp1_hit"]:
                realized = float(sig["realized_r"])
                risk = float(sig["risk"])
                remaining = max(
                    0.0, 1.0 - float(sig.get("closed_fraction", 0.0))
                )
                if risk > 0 and remaining > 0:
                    stop = float(sig["stop"])
                    entry = float(sig["entry"])
                    if is_up:
                        realized += remaining * (stop - entry) / risk
                    else:
                        realized += remaining * (entry - stop) / risk
                self._close_signal(sig, "BE", realized)
            else:
                self._close_signal(sig, "LOSS", -1.0)
            return True

        changed = False
        hit_tp1 = False
        levels = [
            ("tp1", "tp1_hit", float(sig["tp1"]), sig["r1"], TP1_CLOSE),
            ("tp2", "tp2_hit", float(sig["tp2"]), sig["r2"], TP2_CLOSE),
            ("tp3", "tp3_hit", float(sig["tp3"]), sig["r3"], TP3_CLOSE),
        ]

        for _name, hit_key, level, r_mult, fraction in levels:
            if sig.get(hit_key):
                continue
            reached = price >= level if is_up else price <= level
            if not reached:
                break

            sig[hit_key] = True
            sig["realized_r"] = float(sig["realized_r"]) + fraction * float(r_mult)
            sig["closed_fraction"] = float(sig["closed_fraction"]) + fraction
            changed = True

            if hit_key == "tp1_hit":
                hit_tp1 = True
                # Trail the stop: classic breakeven (entry) or part-way
                # towards TP1.  The formula works for both directions: for
                # a short TP1 < entry, so the stop moves into profit.
                entry = float(sig["entry"])
                tp1_frac = float(
                    sig.get("tp1_stop_fraction", TP1_STOP_FRACTION)
                )
                if tp1_frac > 0:
                    sig["stop"] = entry + tp1_frac * (
                        float(sig["tp1"]) - entry
                    )
                else:
                    sig["stop"] = entry

            if hit_key == "tp2_hit":
                # Win-stop: after TP2 the stop trails towards TP2, locking
                # profit on the remaining fraction.  Only ever moves the
                # stop into profit, never back.
                entry = float(sig["entry"])
                tp2_frac = float(
                    sig.get("tp2_stop_fraction") or TP2_STOP_FRACTION
                )
                if tp2_frac > 0:
                    candidate = entry + tp2_frac * (
                        float(sig["tp2"]) - entry
                    )
                    if is_up and candidate > float(sig["stop"]):
                        sig["stop"] = candidate
                    elif not is_up and candidate < float(sig["stop"]):
                        sig["stop"] = candidate

            if hit_key == "tp3_hit":
                self._close_signal(sig, "WIN", float(sig["realized_r"]))
                return True

        if hit_tp1 and sig.get("status") == "ACTIVE":
            # A same-tick TP3 already produced its own WIN notice; only a
            # trade that is still running tells the user about the TP1.
            self._push(
                tp1_notice(
                    self._symbol_of(sig),
                    str(sig["direction"]),
                    float(sig["tp1"]),
                    float(sig["stop"]),
                    float(sig["realized_r"]),
                )
            )
        return changed

    def _symbol_of(self, sig: dict[str, Any]) -> str:
        """The symbol key of an active-signal dict (stored outside it)."""
        return next(
            (s for s, item in self.active_signals.items() if item is sig),
            str(sig.get("id", "?")),
        )

    def _expire_signal(self, sig: dict[str, Any], price: float | None) -> None:
        remaining = max(0.0, 1.0 - float(sig.get("closed_fraction", 0.0)))
        realized = float(sig.get("realized_r", 0.0))
        pnl = realized
        if remaining > 0 and price and price > 0:
            risk = float(sig["risk"])
            if risk > 0:
                if sig["direction"] == "UP":
                    move_r = (float(price) - float(sig["entry"])) / risk
                else:
                    move_r = (float(sig["entry"]) - float(price)) / risk
                pnl += remaining * move_r
        self._close_signal(sig, "EXPIRED", pnl)

    def _close_signal(self, sig: dict[str, Any], status: str, pnl_r: float) -> None:
        symbol = self._symbol_of(sig)
        sig["status"] = status
        self.active_signals.pop(symbol, None)
        record_outcome(
            str(sig.get("id", "")),
            str(symbol),
            str(sig.get("direction", "")),
            status,
            float(pnl_r),
            float(sig.get("entry", 0.0)),
            strategy=str(sig.get("strategy") or ""),
        )

        # Active signals opened before /start belong to the previous session
        # and must not distort the new session's winrate.
        opened_at = sig.get("opened_at")
        in_session = not isinstance(opened_at, datetime) or (
            opened_at >= self.session_started_at
        )

        if in_session:
            if status == "WIN":
                self.session_stats["win"] += 1
            elif status == "LOSS":
                self.session_stats["loss"] += 1
            elif status == "BE":
                self.session_stats["be"] += 1
            elif status == "EXPIRED":
                self.session_stats["expired"] += 1

            self.session_stats["pending"] = max(
                0, int(self.session_stats.get("pending", 0)) - 1
            )
            self.session_stats["total_pnl_r"] += float(pnl_r)

        # Per-strategy counters: the week-test verdict table.
        strategy_bucket = self._strategy_bucket(
            str(sig.get("strategy") or "indicator")
        )
        if status == "WIN":
            strategy_bucket["win"] += 1
        elif status == "LOSS":
            strategy_bucket["loss"] += 1
        elif status == "BE":
            strategy_bucket["be"] += 1
        elif status == "EXPIRED":
            strategy_bucket["expired"] += 1
        strategy_bucket["pending"] = max(
            0, int(strategy_bucket.get("pending", 0)) - 1
        )
        strategy_bucket["total_pnl_r"] = (
            float(strategy_bucket.get("total_pnl_r", 0.0)) + float(pnl_r)
        )

        if status == "WIN":
            self.global_stats["win"] += 1
        elif status == "LOSS":
            self.global_stats["loss"] += 1
        elif status == "BE":
            self.global_stats["be"] += 1
        elif status == "EXPIRED":
            self.global_stats["expired"] += 1

        self.global_stats["pending"] = max(
            0, int(self.global_stats.get("pending", 0)) - 1
        )
        pnl_r = float(pnl_r)
        self.global_stats["total_pnl_r"] += pnl_r

        self._save_stats()
        self._save_active()
        logger.info(
            "Трекер: %s закрыт как %s, PnL=%+.2fR (realized=%.2fR)",
            symbol,
            status,
            pnl_r,
            float(sig.get("realized_r", 0.0)),
        )
        self._push(
            outcome_notice(
                symbol,
                str(sig.get("direction", "")),
                status,
                pnl_r,
            )
        )

    def expire_stale(self, now: datetime | None = None) -> int:
        now = now or datetime.now()
        expired = 0
        for symbol, sig in list(self.active_signals.items()):
            expires_at = sig.get("expires_at")
            if isinstance(expires_at, datetime) and now >= expires_at:
                self._expire_signal(sig, float(sig.get("last_price", sig["entry"])))
                expired += 1
        if expired:
            logger.info("Истекло сигналов: %s", expired)
        return expired

    def reset_session(self) -> None:
        self.session_stats = _new_stats()
        self.session_started_at = datetime.now()

    def strategy_table_text(self) -> str:
        """All registered strategies with their stats (or dashes if idle)."""
        from strategies.registry import EXTRA_STRATEGIES_MAP

        # Every strategy the bot knows about, including idle ones.
        all_names = sorted(
            {"indicator", "smc"} | set(EXTRA_STRATEGIES_MAP.keys())
        )
        width = max(len(name) for name in all_names)
        rows = [
            f"{'стратегия':<{width}}  сд  ✅  ❌  ⚖️  ⌛  ⏳  PnL"
        ]
        for name in all_names:
            bucket = self.strategy_stats.get(name)
            if bucket is None:
                rows.append(f"{name:<{width}}   —  —  —  —  —  —     —")
                continue
            rows.append(
                f"{name:<{width}}  {bucket['total']:>2}  "
                f"{bucket['win']:>2}  {bucket['loss']:>2}  "
                f"{bucket['be']:>2}  {bucket['expired']:>2}  "
                f"{bucket['pending']:>2}  "
                f"{bucket['total_pnl_r']:+.2f}R"
            )
        return "<code>" + "\n".join(rows) + "</code>"

    def get_stats_text(self, session_start_time: datetime) -> str:
        def block(stats: dict) -> str:
            decided = stats["win"] + stats["loss"]
            winrate = (
                f"{stats['win'] / decided * 100:.1f}%"
                if decided > 0
                else "—"
            )
            return "\n".join(
                [
                    metric_row(
                        ("Сделок", str(stats["total"])),
                        ("Винрейт", winrate),
                        ("PnL", f"{stats['total_pnl_r']:+.2f}R"),
                    ),
                    counts_line(
                        win=stats["win"],
                        loss=stats["loss"],
                        be=stats["be"],
                        expired=stats["expired"],
                        pending=stats["pending"],
                    ),
                ]
            )

        parts = [
            "📊 <b>СТАТИСТИКА</b>",
            "",
            f"<b>За всё время</b>\n{block(self.global_stats)}",
            "",
            "<b>Сессия</b> "
            f"({session_start_time.strftime('%d.%m %H:%M')})\n"
            f"{block(self.session_stats)}",
        ]

        # All strategies grouped by horizon.
        from config import HORIZON_BADGES
        parts += [
            "",
            f"{HORIZON_BADGES['scalp']} <b>(5m, TTL 8ч)</b>",
            self.strategy_table_text(),
        ]
        # Intraday and swing profiles are not launched yet — placeholders
        # so the user sees the full picture from day one.
        for horizon, note in (
            ("intraday", "ещё не запущены"),
            ("swing", "ещё не запущены"),
        ):
            hb = self.horizon_stats.get(horizon)
            if hb and hb.get("total", 0) > 0:
                parts += [
                    "",
                    f"{HORIZON_BADGES[horizon]}",
                    f"<code>сделок: {hb['total']}</code>",
                ]
            else:
                parts += [
                    "",
                    f"{HORIZON_BADGES[horizon]} <i>({note})</i>",
                ]

        return "\n".join(parts)

    def describe_active(self) -> str:
        """Plain text (also used in logs): no HTML entities here."""
        if not self.active_signals:
            return "Активных сигналов нет."
        width = max(len(symbol) for symbol in self.active_signals)
        lines = [f"📍 Активных сигналов: {len(self.active_signals)}"]
        for symbol, sig in sorted(self.active_signals.items()):
            dot = "🟢" if sig["direction"] == "UP" else "🔴"
            entry = sig["entry"]
            stop = sig["stop"]
            tp1 = sig["tp1"]
            lines.append(
                f"{dot} {symbol:<{width}}  "
                f"вход {entry:.8g} → TP1 {tp1:.8g} · стоп {stop:.8g}"
            )
        return "\n".join(lines)
