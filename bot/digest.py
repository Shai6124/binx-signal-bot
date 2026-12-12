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
GOLD = "#f0b90b"


def load_outcomes(path=None) -> list:
    """Closed trades from the journal: [(datetime, pnl_r, strategy), ...] sorted."""
    journal = Path(path or SIGNAL_JOURNAL_FILE)
    if not journal.exists():
        return []
    outcomes: list[tuple[datetime, float, str]] = []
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
        outcomes.append(
            (
                when,
                float(record.get("pnl_r") or 0.0),
                str(record.get("strategy") or ""),
            )
        )
    outcomes.sort(key=lambda item: item[0])
    return outcomes


def build_equity_photo(outcomes, out_path) -> Path | None:
    """Champion vs shadow cumulative R curves over time, one photo.

    Two lines on a time axis (not deal index: the shadow trades ten times
    more, so index axes would lie).  Champion = everything that is really
    sent (no ``shadow:`` prefix); the rest is the virtual layer.
    """
    if not outcomes:
        return None
    champion = [item for item in outcomes if not item[2].startswith("shadow:")]
    shadow = [item for item in outcomes if item[2].startswith("shadow:")]
    if len(champion) + len(shadow) < 2:
        return None

    figure, axis = plt.subplots(figsize=(9.0, 4.5), dpi=110)
    figure.patch.set_facecolor(BG)
    axis.set_facecolor(BG)

    def draw(series, color, label):
        if len(series) < 1:
            return 0.0, 0.0
        times = [item[0] for item in series]
        values: list[float] = []
        total = 0.0
        for _when, pnl, _strategy in series:
            total += pnl
            values.append(total)
        axis.plot(times, values, color=color, linewidth=2, label=label)
        peak = max(values)
        dd = max(
            peak - value for value in values
        )
        return total, dd

    champ_total, champ_dd = draw(champion, GREEN, "Чемпион (живые)")
    shadow_total, shadow_dd = draw(shadow, GOLD, "Тень (виртуально)")

    axis.axhline(0.0, color="#787b86", linewidth=0.8)
    axis.grid(color=GRID, linewidth=0.5)
    axis.set_ylabel("накоплено R", color=TEXT)
    for spine in axis.spines.values():
        spine.set_color(GRID)
    axis.tick_params(colors=TEXT)
    axis.legend(facecolor=BG, edgecolor=GRID, labelcolor=TEXT)
    axis.set_title(
        f"Чемпион {champ_total:+.2f}R (DD {champ_dd:.1f}) · "
        f"Тень {shadow_total:+.2f}R (DD {shadow_dd:.1f}) · "
        f"сделок: {len(champion)}/{len(shadow)}",
        color=TEXT,
    )
    figure.tight_layout()
    figure.savefig(out_path, facecolor=figure.get_facecolor())
    plt.close(figure)
    return Path(out_path)
