"""Economic news calendar: veto entries around high-impact releases.

Indices, metals and forex are heavily affected by scheduled economic
releases (CPI, FOMC, NFP).  A single CPI print can move gold 2-3% in
five minutes and blow through every stop.  This module reads a simple
text calendar, classifies events by impact and provides the veto /
position-protection logic for every trading profile.

The calendar file is a plain text list, one event per line:
    2026-01-10 15:30 CPI HIGH
    2026-01-15 21:00 FOMC HIGH
    2026-01-07 16:00 ISM_SERVICES MEDIUM

The user updates it once a month (2 minutes of work).
"""

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

_EVENT_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})\s+(\S+)\s+(HIGH|MEDIUM|LOW)\s*$"
)

IMPACT_LEVELS = ("HIGH", "MEDIUM", "LOW")


@dataclass(frozen=True)
class NewsEvent:
    when: datetime  # UTC
    name: str       # CPI, FOMC, NFP, ...
    impact: str     # HIGH / MEDIUM / LOW


def _parse_line(line: str) -> NewsEvent | None:
    match = _EVENT_RE.match(line.strip())
    if not match:
        return None
    date_str, time_str, name, impact = match.groups()
    try:
        when = datetime.strptime(
            f"{date_str} {time_str}", "%Y-%m-%d %H:%M"
        ).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return NewsEvent(when=when, name=name, impact=impact.upper())


def load_calendar(path: str | Path) -> list[NewsEvent]:
    """Load events from the calendar file, sorted by time."""
    file = Path(path)
    if not file.exists():
        logger.info("Новостной календарь не найден: %s", path)
        return []
    events: list[NewsEvent] = []
    try:
        for line in file.read_text(encoding="utf-8").splitlines():
            event = _parse_line(line)
            if event:
                events.append(event)
            elif line.strip() and not line.strip().startswith("#"):
                logger.warning("Календарь: непонятная строка: %s", line.strip())
    except OSError as exc:
        logger.warning("Не удалось прочитать календарь: %s", exc)
    events.sort(key=lambda e: e.when)
    return events


class NewsGuard:
    """Checks whether trading is allowed at a given moment.

    Each trading profile calls ``veto_reason`` before opening a new
    position.  A return of None means "go ahead"; a non-None string
    explains the veto for the journal.
    """

    def __init__(
        self,
        events: list[NewsEvent],
        veto_high_minutes: int = 30,
        veto_medium_minutes: int = 15,
    ):
        self.events = events
        self.veto_high = timedelta(minutes=veto_high_minutes)
        self.veto_medium = timedelta(minutes=veto_medium_minutes)

    def _nearby(
        self, now: datetime, window: timedelta, min_impact: str
    ) -> NewsEvent | None:
        """Closest event within the window at or above the impact level.

        IMPACT_LEVELS = ("HIGH", "MEDIUM", "LOW"): lower index = stronger.
        min_impact="HIGH" keeps only HIGH events; "MEDIUM" keeps
        HIGH and MEDIUM.  Events with a HIGHER index (weaker impact)
        are filtered out.
        """
        best: NewsEvent | None = None
        threshold = IMPACT_LEVELS.index(min_impact)
        for event in self.events:
            delta = abs((event.when - now).total_seconds())
            if delta > window.total_seconds():
                continue
            if IMPACT_LEVELS.index(event.impact) > threshold:
                continue  # weaker than the minimum -> ignore
            if best is None or delta < abs((best.when - now).total_seconds()):
                best = event
        return best

    def veto_reason(
        self,
        now: datetime,
        respect_medium: bool = True,
    ) -> str | None:
        """Return a veto reason or None if trading is allowed.

        ``respect_medium=False`` makes the guard sensitive only to
        HIGH-impact events (for the position profile on metals).
        """
        if not self.events:
            return None
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        high = self._nearby(now, self.veto_high, "HIGH")
        if high:
            delta_min = int(
                abs((high.when - now).total_seconds()) / 60
            )
            direction = "до" if high.when >= now else "после"
            return (
                f"news_high:{high.name} {direction} {delta_min}мин"
            )

        if respect_medium:
            medium = self._nearby(now, self.veto_medium, "MEDIUM")
            if medium:
                delta_min = int(
                    abs((medium.when - now).total_seconds()) / 60
                )
                direction = "до" if medium.when >= now else "после"
                return (
                    f"news_medium:{medium.name} {direction} {delta_min}мин"
                )

        return None

    def upcoming(self, now: datetime, hours: int = 24) -> list[NewsEvent]:
        """Events within the next N hours, for the digest."""
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        window = timedelta(hours=hours)
        return [
            e
            for e in self.events
            if timedelta(0) <= (e.when - now) <= window
        ]
