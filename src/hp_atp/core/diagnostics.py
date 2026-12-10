"""Opt-in, bounded instrumentation for the running application."""

import os
from collections import defaultdict, deque
from ctypes import Structure, byref, c_size_t, sizeof
from pathlib import Path
from threading import Lock
from time import monotonic, process_time


def resident_bytes():
    if os.name == "nt":
        from ctypes import WinDLL, wintypes

        class ProcessCounters(Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
                        *((name, c_size_t) for name in
                          ("peak_rss", "rss", "peak_paged", "paged", "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile"))]

        kernel = WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        get_memory = WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
        get_memory.argtypes = (wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD)
        counters = ProcessCounters()
        counters.cb = sizeof(counters)
        return counters.rss if get_memory(kernel.GetCurrentProcess(), byref(counters), counters.cb) else None
    try:
        with Path("/proc/self/status").open(encoding="ascii") as source:
            return next(int(line.split()[1]) * 1024 for line in source if line.startswith("VmRSS:"))
    except (OSError, ValueError, StopIteration):
        return None


class Diagnostics:
    def __init__(self):
        self.enabled = False
        self.started = monotonic()
        self.lock = Lock()
        self.samples = defaultdict(lambda: deque(maxlen=600))
        self.counts = defaultdict(int)
        self.generation = 0
        self.previous_sample = None

    def set_enabled(self, enabled):
        with self.lock:
            self.enabled = enabled
            self.generation += 1
            self.previous_sample = None
            self.samples.clear()
            self.counts.clear()

    def measure(self, key, operation, *args, **kwargs):
        if not self.enabled:
            return operation(*args, **kwargs)
        generation = self.generation
        start = monotonic()
        try:
            return operation(*args, **kwargs)
        finally:
            self.add(key, (monotonic() - start) * 1000, generation=generation)

    def add(self, key, milliseconds, *, generation=None):
        with self.lock:
            if self.enabled and (generation is None or generation == self.generation):
                self.samples[key].append(milliseconds)
                self.counts[key] += 1

    def increment(self, key, count=1):
        with self.lock:
            if self.enabled:
                self.counts[key] += count

    def sample_started(self):
        if self.enabled:
            now = monotonic()
            if self.previous_sample is not None:
                self.add("sample_period", (now - self.previous_sample) * 1000)
            self.previous_sample = now

    def snapshot(self):
        with self.lock:
            samples = {key: tuple(values) for key, values in self.samples.items()}
            count = dict(self.counts)
        summary = {}
        for key, values in samples.items():
            ordered = sorted(values)
            summary[key] = (sum(values) / len(values), ordered[int((len(values) - 1) * .95)], ordered[-1])
        return summary, count

    @staticmethod
    def process_snapshot():
        return monotonic(), process_time(), resident_bytes()
