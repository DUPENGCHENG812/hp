"""Bounded trend event model shared by live and history views."""

from collections import deque
from dataclasses import dataclass

CATEGORIES = ("run", "actuator", "control", "protection", "comm", "stability", "user")
CATEGORY_COLORS = {
    "run": "#2563EB",
    "actuator": "#7C3AED",
    "control": "#0891B2",
    "protection": "#DC2626",
    "comm": "#D97706",
    "stability": "#16A34A",
    "user": "#111827",
}


@dataclass(frozen=True, slots=True)
class TrendEvent:
    timestamp: float
    category: str
    label: str
    detail: str = ""


class TrendEventStore:
    """Keep a bounded, deduplicated event history for plotting."""

    def __init__(self, limit=2000):
        self.limit = limit
        self._events = deque(maxlen=limit)
        self.revision = 0

    def add(self, timestamp, category, label, detail=""):
        if category not in CATEGORIES or not label:
            return None
        # Repeated status renders must not duplicate the same transition.
        if self._events and self._events[-1] == TrendEvent(timestamp, category, label, detail):
            return None
        event = TrendEvent(float(timestamp), category, str(label), str(detail))
        self._events.append(event)
        self.revision += 1
        return event

    def __len__(self):
        return len(self._events)

    def events(self):
        return tuple(self._events)

    def latest(self):
        return self._events[-1] if self._events else None

    def visible(self, categories, limit=240):
        categories = set(categories)
        return tuple(event for event in self._events if event.category in categories)[-limit:]
