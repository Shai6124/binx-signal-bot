"""Daily Telegram digest: text summary + equity curve photo.

The digest reads closed-trade outcomes from the signal journal, builds the
cumulative R curve and renders it as a photo in the bot's dark chart style.
"""

import json
import logging
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from config import SIGNAL_JOURNAL_FILE  # noqa: E402

logger = logging.getLogger(__name__)

BG = "#131722"
GRID = "#2a2e39"
TEXT = "#d1d4dc"
GREEN = "#26a69a"


def load_outcomes(path=None) -> list:
    """Closed trades from the journal: [(datetime, pnl_r), ...] sorted."""
    journal = Path(path or SIGNAL_JOURNAL_FILE)
    if not journal.exists():
        return []
    outcomes: list[tuple[datetime, float]] = []
    try:
        raw = journal.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        logger.warning("Не удалось прочитать журнал: %s", exc)
        return []
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except Exception:
            continue
        if not isinstance(record, dict):
            continue
        if record.get("event") != "outcome":
            continue
        try:
            when = datetime.fromisoformat(record["ts"])
        except Exception:
            continue
        outcomes.append((when, float(record.get("pnl_r") or 0.0)))
    outcomes.sort(key=lambda item: item[0])
    return outcomes


def build_equity_photo(outcomes, out_path) -> Path | None:
    """Render the cumulative R curve; None when there is nothing to draw."""
    if len(outcomes) < 2:
        return None
    curve: list[float] = []
    total = 0.0
    for _when, pnl in outcomes:
        total += pnl
        curve.append(total)

    peak = curve[0]
    max_dd = 0.0
    for value in curve:
        peak = max(peak, value)
        max_dd = max(max_dd, peak - value)

    figure, axis = plt.subplots(figsize=(9.0, 4.5), dpi=110)
    figure.patch.set_facecolor(BG)
    axis.set_facecolor(BG)
    x = range(len(curve))
    axis.plot(x, curve, color=GREEN, linewidth=2)
    axis.fill_between(x, curve, min(min(curve), 0.0), color=GREEN, alpha=0.12)
    axis.axhline(0.0, color="#787b86", linewidth=0.8)
    axis.grid(color=GRID, linewidth=0.5)
    axis.set_xlabel("сделки (по порядку закрытия)", color=TEXT)
    axis.set_ylabel("накоплено R", color=TEXT)
    for spine in axis.spines.values():
        spine.set_color(GRID)
    axis.tick_params(colors=TEXT)
    axis.set_title(
        f"Кривая эпохи · {total:+.2f}R · max DD {max_dd:.1f}R · "
        f"сделок: {len(curve)}",
        color=TEXT,
    )
    figure.tight_layout()
    figure.savefig(out_path, facecolor=figure.get_facecolor())
    plt.close(figure)
    return Path(out_path)
