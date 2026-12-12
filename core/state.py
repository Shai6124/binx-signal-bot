from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class BotState:
    """Shared runtime state, safe to pass between modules.

    The previous version used ``from main import BOT_RUNNING`` and then assigned
    a local variable, so /stop never changed the real flag.  A small object
    removes that class of bugs completely.
    """

    running: bool = True
    session_start: datetime = field(default_factory=datetime.now)

    def start_session(self) -> None:
        self.running = True
        self.session_start = datetime.now()

    def stop(self) -> None:
        self.running = False


@dataclass
class AppContext:
    bot: Any
    tracker: Any
    state: BotState
    user_id: int
    web_url: str
    # Optional shadow tracker: candidate strategies trade virtually and
    # never send anything; None when SHADOW_STRATEGIES is empty.
    shadow_tracker: Any = None
    # Optional mirror tracker: champion entries re-traded 1:1 with an
    # alternative geometry (challenger), in its own files.
    mirror_tracker: Any = None
