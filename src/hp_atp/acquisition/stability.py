"""Evaluate stability from distinct, valid observations in a rolling time window."""

from collections import deque
from dataclasses import dataclass
from math import isfinite
from statistics import mean, pstdev


@dataclass(frozen=True, slots=True)
class StabilityConfig:
    key: str = ""
    window_s: float = 60
    maximum_range: float = 0
    maximum_stddev: float = 0
    maximum_slope: float = 0
    hold_s: float = 30
    maximum_gap_s: float = 5

    def __post_init__(self):
        numbers = (self.window_s, self.maximum_range, self.maximum_stddev, self.maximum_slope,
                   self.hold_s, self.maximum_gap_s)
        if not isinstance(self.key, str) or any(
            type(value) not in (float, int) or not isfinite(value) or value < 0 for value in numbers
        ) or not 0 < self.maximum_gap_s <= self.window_s or self.window_s > 3600:
            raise ValueError("stability_invalid")


@dataclass(frozen=True, slots=True)
class StabilityResult:
    status: str
    span: float | None = None
    stddev: float | None = None
    slope: float | None = None
    stable_since: float | None = None
    valid_since: float | None = None


class StabilityMonitor:
    def __init__(self, settings):
        self.settings = settings
        self.reset()

    def reset(self):
        self.samples = deque(maxlen=40000)
        self.source = None
        self.qualifying_since = None
        self.valid_since = None
        self.result = StabilityResult("stability_waiting")

    def update(self, sample, now):
        settings = self.settings
        if not settings.key:
            return self.result
        stamp = sample.timestamp.timestamp() if sample and sample.timestamp else None
        if (sample is None or sample.value is None or not isfinite(sample.value) or stamp is None
                or not 0 <= now - stamp <= settings.maximum_gap_s):
            self.reset()
            return self.result
        if (self.source != sample.source or self.samples and
                (stamp < self.samples[-1][0] or stamp - self.samples[-1][0] > settings.maximum_gap_s)):
            self.reset()
        self.source = sample.source
        if self.samples and stamp == self.samples[-1][0]:
            return self.result
        if self.valid_since is None:
            self.valid_since = stamp
        self.samples.append((stamp, sample.value))
        target = stamp - settings.window_s
        while len(self.samples) > 1 and self.samples[1][0] <= target:
            self.samples.popleft()
        if len(self.samples) < 2 or self.samples[0][0] > target:
            self.result = StabilityResult("stability_waiting", valid_since=self.valid_since)
            return self.result
        times, values = zip(*self.samples, strict=True)
        times = [time - target for time in times]
        if times[0] < 0:
            fraction = -times[0] / (times[1] - times[0])
            values = (values[0] + fraction * (values[1] - values[0]), *values[1:])
            times[0] = 0
        center = mean(times)
        value_center = mean(values)
        slope = (sum((time - center) * (value - value_center) for time, value in zip(times, values, strict=True))
                 / sum((time - center) ** 2 for time in times))
        span, deviation = max(values) - min(values), pstdev(values)
        if span > settings.maximum_range or deviation > settings.maximum_stddev or abs(slope) > settings.maximum_slope:
            self.qualifying_since = None
        elif self.qualifying_since is None:
            self.qualifying_since = stamp
        stable = self.qualifying_since is not None and stamp - self.qualifying_since >= settings.hold_s
        status = "stability_stable" if stable else "stability_unstable"
        stable_since = self.qualifying_since + settings.hold_s if stable else None
        self.result = StabilityResult(status, span, deviation, slope, stable_since, self.valid_since)
        return self.result
