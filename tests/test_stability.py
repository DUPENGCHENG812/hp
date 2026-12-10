from datetime import UTC, datetime

from hp_atp.acquisition.monitor import MonitorValue
from hp_atp.acquisition.stability import StabilityConfig, StabilityMonitor


def test_window_requires_distinct_samples_and_marks_stable_interval():
    monitor = StabilityMonitor(StabilityConfig("measurement:sa", 4, 0.5, 0.2, 0.15, 2, 2))
    for index in range(7):
        point = MonitorValue(300, "K", datetime.fromtimestamp(index, UTC), "MEASURED")
        result = monitor.update(point, index)
        assert result.status == ("stability_waiting" if index < 4 else
                                 "stability_unstable" if index < 6 else "stability_stable")
    assert (result.valid_since, result.stable_since) == (0, 6)
    stale = monitor.update(point, 9)
    assert stale.status == "stability_waiting"
    assert stale.valid_since is None


def test_slope_and_provenance_reset():
    monitor = StabilityMonitor(StabilityConfig("measurement:sa", 2, 10, 10, 0.1, 0, 2))
    for index in range(3):
        point = MonitorValue(index, "K", datetime.fromtimestamp(index, UTC), "SIMULATED")
        result = monitor.update(point, index)
    assert result.status == "stability_unstable"
    assert result.slope == 1
    measured = MonitorValue(7, "K", datetime.fromtimestamp(3, UTC), "MEASURED")
    assert monitor.update(measured, 3).valid_since == 3
