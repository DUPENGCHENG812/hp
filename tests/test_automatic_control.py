import pytest

from hp_atp.core.automatic_control import AutomaticControl, Feedback, LoopConfig, Startup
from hp_atp.core.control_settings import ControlSettings
from hp_atp.core.protection import ControlProtection, control_protection
from hp_atp.simulation.config import SimulationConfig


def loops():
    return {
        "compressor": LoopConfig("PID", 290, 2, 0.5, 0.1, 1, 0, 90, 2, -1),
        "eev": LoopConfig("PI", 5, 3, 0.5, 0, 2, 0, 500, 10, 1),
    }


def test_ff_feedback_is_bumpless_and_fault_requires_confirmation():
    controller = AutomaticControl(Startup(20, 80, 2, 10, 40, "targets_reached"), loops())
    sensor = {"compressor": 295, "eev": 9}
    clear = ControlProtection("clear")
    controller.start(0, {"compressor": 0, "eev": 0})
    assert controller.state == "Pre-check"
    assert controller.step(1, sensor, clear) == {"compressor": 10, "eev": 40}
    assert controller.step(2, sensor, clear) == {"compressor": 20, "eev": 80}
    assert controller.state == "Running FB"
    assert controller.step(2.5, sensor, clear) == {"compressor": 20, "eev": 80}
    limited = controller.step(4, {"compressor": 310, "eev": 30}, ControlProtection("limit"))
    assert limited["compressor"] <= 20 and limited["eev"] <= 80
    assert controller.step(5, sensor, ControlProtection("stop", "high")) == {}
    assert controller.state == "Fault"
    with pytest.raises(ValueError):
        controller.reset(False)
    controller.reset(True)
    assert controller.state == "Standby"


def test_feedback_anti_windup_and_independent_sampling():
    config = LoopConfig("PI", 5, 2, 1, 0, 2, 0, 10, 1, 1)
    loop = Feedback(config, 5, 5, 0)
    assert loop.update(0, 1)[-1] == 5
    for now in (2, 4, 6):
        loop.update(0, now)
    assert loop.output == 10 and loop.integral == 5
    assert loop.update(10, 8)[-1] == 8


def test_protection_priority_fixed_ceiling_and_invalid_data():
    warning = {"high": 8e6, "discharge": 360}
    limit = {"high": 9e6, "discharge": 390}
    assert control_protection({"high": 8.5e6, "discharge": 350}, warning, limit, healthy=True).level == "warning"
    assert control_protection({"high": 9.5e6, "discharge": 350}, warning, limit, healthy=True).level == "limit"
    assert control_protection({"high": 8e6, "discharge": 403.15}, warning, limit, healthy=True).level == "stop"
    assert control_protection({"high": 10.5e6, "discharge": 350}, warning, limit, healthy=True).level == "stop"
    assert control_protection({}, warning, limit, healthy=False).level == "stop"


def test_settings_refuse_relaxed_stage_ceiling():
    from dataclasses import asdict
    document = dict(startup=asdict(Startup(20, 80, 2, 10, 40, "elapsed")),
                    loops={key: asdict(loop) for key, loop in loops().items()},
                    warning={"high": 8e6, "discharge": 360}, limit={"high": 9e6, "discharge": 390})
    actuators = SimulationConfig.load().actuators
    assert ControlSettings.from_document(document, actuators).startup.seconds == 2
    document["limit"]["high"] = 11e6
    with pytest.raises(ValueError):
        ControlSettings.from_document(document, actuators)
