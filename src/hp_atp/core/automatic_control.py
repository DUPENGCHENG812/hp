"""Simulation-ready FF/FB controller. Transport and protection are injected by the caller."""
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class LoopConfig:
    algorithm: str
    target: float
    kp: float
    ki: float
    kd: float
    period: float
    lower: float
    upper: float
    rate: float
    direction: int

    def __post_init__(self):
        values = (self.target, self.kp, self.ki, self.kd, self.period, self.lower, self.upper, self.rate)
        if (self.algorithm not in ("PI", "PID") or type(self.direction) is not int or self.direction not in (-1, 1)
                or not all(type(value) in (int, float) and isfinite(value) for value in values)
                or min(self.kp, self.ki, self.kd) < 0 or self.period <= 0 or self.rate <= 0 or self.lower >= self.upper):
            raise ValueError("Invalid feedback settings")


@dataclass(frozen=True)
class Startup:
    compressor: float
    eev: float
    seconds: float
    compressor_rate: float
    eev_rate: float
    switch: str
    coefficients: tuple = ()

    def __post_init__(self):
        values = (self.compressor, self.eev, self.seconds, self.compressor_rate, self.eev_rate, *self.coefficients)
        if (self.switch not in ("elapsed", "targets_reached")
                or not all(type(value) in (int, float) and isfinite(value) for value in values)
                or min(self.seconds, self.compressor_rate, self.eev_rate) <= 0):
            raise ValueError("Invalid startup settings")


def clamp(value, lower, upper):
    return min(upper, max(lower, value))


class Feedback:
    def __init__(self, config, output, measurement, now):
        self.config = config
        self.output, self.measurement, self.last = output, measurement, now
        self.integral = output - config.kp * config.direction * (config.target - measurement)

    def update(self, measurement, now):
        cfg = self.config
        dt = now - self.last
        error = cfg.direction * (cfg.target - measurement)
        p = cfg.kp * error
        if dt < cfg.period:
            return p, self.integral, 0., p + self.integral, self.output
        d = -cfg.direction * cfg.kd * (measurement - self.measurement) / dt if cfg.algorithm == "PID" else 0.
        lower = max(cfg.lower, self.output - cfg.rate * dt)
        upper = min(cfg.upper, self.output + cfg.rate * dt)
        increment = cfg.ki * error * dt
        theoretical = p + self.integral + increment + d
        if not ((theoretical > upper and increment > 0) or (theoretical < lower and increment < 0)):
            self.integral += increment
        theoretical = p + self.integral + d
        self.output = clamp(theoretical, lower, upper)
        self.last, self.measurement = now, measurement
        return p, self.integral, d, theoretical, self.output


class AutomaticControl:
    def __init__(self, startup, loops, ff_model=None):
        self.startup, self.loops = startup, loops
        self.ff_model = ff_model
        self.state = "Standby"
        self.started = self.last = 0.
        self.outputs = {}
        self.feedback = {}
        self.telemetry = {}

    def start(self, now, outputs):
        if self.state != "Standby":
            raise ValueError("Automatic controller is not in Standby")
        self.state = "Pre-check"
        self.started = self.last = now
        self.outputs = dict(outputs)

    def stop(self):
        if self.state not in ("Standby", "Fault"):
            self.state = "Shutdown"

    def reset(self, safe):
        if not safe or self.state != "Fault":
            raise ValueError("Fault reset requires valid inputs and clear protection")
        self.state = "Standby"

    def step(self, now, inputs, protection, *, stopped=False):
        self.telemetry = {}
        if self.state in ("Standby", "Fault"):
            return {}
        feedback_ready = all(key in inputs and isfinite(inputs[key]) for key in self.loops)
        if protection.level == "stop" or (self.state == "Running FB" and not feedback_ready):
            self.state = "Fault"
            return {}
        if self.state == "Shutdown":
            if stopped:
                self.state = "Standby"
            return {}
        if self.state == "Pre-check":
            self.state = "Startup FF"
        if self.state == "Startup FF":
            targets = {key: getattr(self.startup, key) for key in self.loops}
            if self.ff_model is not None:
                targets = self.ff_model(inputs, self.startup.coefficients)
            targets = {key: clamp(targets[key], cfg.lower, cfg.upper) for key, cfg in self.loops.items()}
            if protection.level == "limit":
                targets = {key: min(target, self.outputs[key]) for key, target in targets.items()}
            dt = max(0., now - self.last)
            for key, target in targets.items():
                current = self.outputs[key]
                delta = getattr(self.startup, key + "_rate") * dt
                self.outputs[key] = clamp(target, current - delta, current + delta)
                self.telemetry[key] = (0., 0., 0., target, self.outputs[key])
            self.last = now
            if (now - self.started >= self.startup.seconds and protection.level != "limit"
                    and (self.startup.switch == "elapsed" or self.outputs == targets)):
                if not feedback_ready:
                    self.state = "Fault"
                    return {}
                self.feedback = {key: Feedback(cfg, self.outputs[key], inputs[key], now)
                                 for key, cfg in self.loops.items()}
                self.state = "Running FB"
        else:
            for key, loop in self.feedback.items():
                previous = self.outputs[key]
                p, i, d, theoretical, output = loop.update(inputs[key], now)
                if protection.level == "limit" and output > previous:
                    output = loop.output = previous
                    loop.integral = output - p - d
                    i = loop.integral
                self.outputs[key] = output
                self.telemetry[key] = (p, i, d, theoretical, output)
        return self.outputs.copy()
