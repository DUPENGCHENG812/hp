import csv
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from threading import Event

import numpy as np
from numpy.typing import NDArray

FloatArray = NDArray[np.float64]


class TrendSeries:
    """Fixed-size chronological ring with fast time-window lookup."""

    def __init__(self, capacity: int) -> None:
        self.times = np.empty(capacity)
        self.values = np.empty(capacity)
        self.size = self.next_index = 0
        self.ordered = True

    def __len__(self) -> int:
        return self.size

    def __iter__(self) -> Iterator[tuple[float, float]]:
        times, values = self.window(float("-inf"))
        return iter(zip(times, values))

    @property
    def latest(self) -> float:
        return float(self.times[self.next_index - 1])

    def append(self, time_s: float, value: float) -> None:
        if self.size and time_s < self.latest:
            self.ordered = False
        self.times[self.next_index] = time_s
        self.values[self.next_index] = value
        self.next_index = (self.next_index + 1) % len(self.times)
        self.size = min(self.size + 1, len(self.times))

    def window(self, since: float) -> tuple[FloatArray, FloatArray]:
        if self.size == len(self.times) and self.next_index:
            sections = (slice(self.next_index, None), slice(0, self.next_index))
        else:
            sections = (slice(0, self.size),)
        times = []
        values = []
        for section in sections:
            x, y = self.times[section], self.values[section]
            if self.ordered:
                start = x.searchsorted(since)
                times.append(x[start:])
                values.append(y[start:])
            else:
                mask = x >= since
                times.append(x[mask])
                values.append(y[mask])
        return np.concatenate(times), np.concatenate(values)


class TrendBuffer:
    def __init__(self, capacity: int) -> None:
        if capacity < 1:
            raise ValueError("Trend capacity must be positive")
        self.capacity = capacity
        self.series: dict[str, TrendSeries] = {}
        self.revision = 0

    def append(self, key: str, time_s: float, value: float) -> None:
        if key not in self.series:
            self.series[key] = TrendSeries(self.capacity)
        self.series[key].append(time_s, value)
        self.revision += 1

    @property
    def latest(self) -> float:
        return max((points.latest for points in self.series.values() if points), default=0.0)

    def display_data(self, key: str, since: float, limit: int = 1800) -> tuple[FloatArray, FloatArray]:
        """Bound rendering load while preserving peaks and invalid-data gaps."""
        if limit < 5:
            raise ValueError("Display limit must be at least five")
        series = self.series.get(key)
        if series is None:
            return np.empty(0), np.empty(0)
        times, values = series.window(since)
        if len(times) <= limit:
            return times, values

        buckets = (limit - 2) // 3
        width = (len(values) + buckets - 1) // buckets
        padded = np.pad(values, (0, -len(values) % width), constant_values=np.nan)
        blocks = padded.reshape(-1, width)
        starts = np.arange(len(blocks)) * width
        finite = np.isfinite(blocks)
        low = np.argmin(np.where(finite, blocks, np.inf), axis=1) + starts
        high = np.argmax(np.where(finite, blocks, -np.inf), axis=1) + starts
        invalid = ~finite
        has_gap = invalid.any(axis=1)
        gap = (np.argmax(invalid, axis=1) + starts)[has_gap]
        indices = np.unique(np.concatenate((low, high, gap, [0, len(values) - 1])))
        indices = indices[indices < len(values)]
        return times[indices], values[indices]


def read_history(path: Path, channels: set[str], limit: int = 4000, cancel: Event | None = None) -> TrendBuffer:
    """Scan the complete file and progressively thin the view to bound its memory."""
    result = TrendBuffer(limit)
    stride = dict.fromkeys(channels, 1)
    counts = dict.fromkeys(channels, 0)
    streams = [(path, "key", "value")] if path.name == "monitor_data.csv" else [(path, "channel", "value_si")]
    calculated = path.with_name("calculated_data.csv")
    if path.name == "measurements.csv" and calculated.is_file():
        streams.append((calculated, "metric", "value_si"))
    if not channels:
        return result
    for source, key_column, value_column in streams:
        if cancel is not None and cancel.is_set():
            return result
        with source.open(encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream)
            required = {key_column, value_column, "valid", "timestamp"}
            if not required.issubset(reader.fieldnames or ()):
                raise ValueError(f"Incomplete CSV header: {source.name}")
            for row in reader:
                if cancel is not None and cancel.is_set():
                    return result
                key = row[key_column]
                alias = (f"measurement:{key}" if source.name == "measurements.csv" else
                         f"metric:{key}" if source.name == "calculated_data.csv" else
                         key.partition(":")[2] if key.startswith(("measurement:", "metric:")) else key)
                for selected in dict.fromkeys((key, alias)):
                    if selected not in channels:
                        continue
                    index = counts[selected]
                    counts[selected] += 1
                    if index % stride[selected]:
                        continue
                    series = result.series.get(selected)
                    if series is not None and len(series) == limit:
                        times, values = series.window(float("-inf"))
                        thinned = TrendSeries(limit)
                        for time_s, value in zip(times[::2], values[::2]):
                            thinned.append(time_s, value)
                        result.series[selected] = thinned
                        stride[selected] *= 2
                        if index % stride[selected]:
                            continue
                    value = float(row[value_column]) if row["valid"] == "1" else float("nan")
                    result.append(selected, datetime.fromisoformat(row["timestamp"]).timestamp(), value)
    return result


class LiveTrendBuffer(TrendBuffer):
    """One live series per stable signal; legacy labels address the same rings."""

    def __init__(self, capacity):
        super().__init__(capacity)
        self.aliases: dict[str, str] = {}
        self.last_valid: dict[str, float] = {}
        self.active: set[str] = set()

    def display_data(self, key, since, limit=1800):
        return super().display_data(self.aliases.get(key, key), since, limit)

    def capture_frame(self, samples, now, *, prefixes):
        absent = {key for key in self.active if key.startswith(prefixes)}
        for key, (value, timestamp) in samples.items():
            if value is None or timestamp is None:
                continue
            stamp = timestamp.timestamp()
            if stamp > self.last_valid.get(key, float("-inf")):
                self.append(key, stamp, value)
                self.last_valid[key] = stamp
                self.active.add(key)
            absent.discard(key)
        # Held frames do not create new points. A valid-to-invalid transition
        # inserts just one explicit gap at detection time.
        for key in sorted(absent):
            self.append(key, now.timestamp(), float("nan"))
        self.active.difference_update(absent)
