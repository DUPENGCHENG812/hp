"""Execute one automatic-control cycle independently of the desktop views."""

from hp_atp.core.protection import ControlProtection, execute_protection_stop
from hp_atp.core.state_machine import SystemState


ACTIVE = {SystemState.RUNNING, SystemState.STOPPING}


def advance_controller(session, controller, settings, decision, inputs, mode, test=None):
    outputs = {}
    if controller:
        if test is None and session.state in {SystemState.DISCONNECTED, SystemState.FAULT, SystemState.EMERGENCY_STOP}:
            if controller.state != "Standby":
                controller.state = "Fault"
        elif test is None and session.state != SystemState.RUNNING:
            controller.stop()
        try:
            outputs = controller.step(session.client.clock(), inputs, decision,
                                      stopped=test is not None or session.state == SystemState.IDLE)
        except Exception:
            controller.state = "Fault"
            decision = ControlProtection("stop", "control_exception")
        if controller.state == "Fault":
            if decision.level != "stop":
                decision = ControlProtection("stop", "Automatic input unavailable or control interrupted")
            if test is not None:
                execute_protection_stop(test)
            elif session.state in ACTIVE:
                session.protection_stop(decision.reason)
        elif test is None and mode == "automatic" and session.state == SystemState.RUNNING:
            pending = {item.actuator_id for item in session.queue}
            if session.active:
                pending.add(session.active.actuator_id)
            for key, value in outputs.items():
                if key not in pending and session.setpoints.get(key) != value:
                    try:
                        session.submit(key, value)
                    except ValueError:
                        # A supervisor may reject a requested increase during limiting.
                        if decision.level != "limit":
                            session.protection_stop("command_rejected")
                            controller.state = "Fault"
                            decision = ControlProtection("stop", "command_rejected")
                            break
    elif test is None and decision.level == "stop" and session.state in ACTIVE:
        session.protection_stop(decision.reason)

    snapshot = {"mode": mode, "state": controller.state if controller else "Standby",
                "protection": decision.level, "reason": decision.reason}
    for key, cfg in settings.loops.items():
        actual = inputs.get(key)
        prefix = f"auto_{key}_"
        snapshot.update({
            prefix + "target": cfg.target, prefix + "actual": actual,
            prefix + "error": cfg.target - actual if actual is not None else None,
            prefix + "final": outputs.get(key) if test is not None else session.dispatched.get(key, session.setpoints.get(key)),
        })
        if controller and key in controller.telemetry:
            p, i, d, calculated, _ = controller.telemetry[key]
            snapshot.update({prefix + name: value for name, value in zip(
                ("p", "i", "d", "calculated"), (p, i, d, calculated), strict=True,
            )})
    return snapshot
